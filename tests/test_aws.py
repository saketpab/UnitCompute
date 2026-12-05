"""Tests for instance_service.py. Uses moto to fake EC2, so no AWS account is needed."""

from unittest.mock import MagicMock
from uuid import uuid4

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from aws import (
    Ec2InstanceService,
    InstanceStateError,
    LaunchUnavailable,
    UnsupportedOS,
    resource_id_for,
)


@pytest.fixture(autouse=True)
def aws(monkeypatch):
    """Fake credentials and an in-memory EC2 for every test."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.delenv("AWS_EC2_KEYNAME", raising=False)
    monkeypatch.delenv("AWS_EC2_SECURITY_GROUP_ID", raising=False)
    with mock_aws():
        yield


@pytest.fixture
def ec2():
    return boto3.client("ec2", region_name="us-east-2")


def launch(ec2, owner="alice", name="vm", ssd_gb=16, request_id=None, os_name="ubuntu"):
    service = Ec2InstanceService(owner, client=ec2)
    resource_id = service.launch(
        resource_id=uuid4(), name=name, ssd_gb=ssd_gb,
        request_id=request_id or uuid4().hex, os_name=os_name,
    )
    return service, resource_id


def client_error(code):
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


def test_launched_instance_is_listed_with_specs(ec2):
    service, resource_id = launch(ec2, name="web", ssd_gb=16)
    [item] = service.list_instances()
    assert item.id == resource_id
    assert item.name == "web"
    assert item.region == "us-east-2"
    assert item.status in {"pending", "running"}
    assert (item.vcpus, item.memory_mib) == (2, 1024)  # t3.micro
    assert item.storage_gb == 16


# moto keeps the "resolve:ssm:" image string as-is, so this checks our code path only.
def test_windows_instance_launches_and_is_listed(ec2):
    service, resource_id = launch(ec2, name="win", ssd_gb=30, os_name="windows")
    [item] = service.list_instances()
    assert item.id == resource_id
    assert item.name == "win"
    assert item.status in {"pending", "running"}
    assert (item.vcpus, item.memory_mib) == (2, 4096)  # t3.medium default for Windows
    assert item.storage_gb == 30
    [raw] = ec2.describe_instances()["Reservations"][0]["Instances"]
    assert raw["InstanceType"] == "t3.medium"


def test_list_is_scoped_to_owner(ec2):
    launch(ec2, owner="alice")
    assert Ec2InstanceService("bob", client=ec2).list_instances() == []


def test_action_on_unknown_or_foreign_instance_returns_false(ec2):
    _, resource_id = launch(ec2, owner="alice")
    bob = Ec2InstanceService("bob", client=ec2)
    assert bob.submit_action(resource_id, "stop") is False
    assert bob.submit_action(uuid4(), "stop") is False


def test_stop_then_start(ec2):
    service, resource_id = launch(ec2)
    assert service.submit_action(resource_id, "stop") is True
    assert service.list_instances()[0].status == "stopped"
    assert service.submit_action(resource_id, "start") is True
    assert service.list_instances()[0].status in {"pending", "running"}


def test_terminated_instance_disappears_from_list(ec2):
    service, resource_id = launch(ec2)
    assert service.submit_action(resource_id, "terminate") is True
    assert service.list_instances() == []
    assert service.submit_action(resource_id, "stop") is False


def test_launch_passes_request_id_as_client_token():
    # moto does not emulate EC2 idempotency, so check the token is sent and let EC2 dedupe.
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    service = Ec2InstanceService("alice", client=ec2)
    service.launch(resource_id=uuid4(), name="vm", ssd_gb=8, request_id="same-token", os_name="ubuntu")
    assert ec2.run_instances.call_args.kwargs["ClientToken"] == "same-token"


@pytest.mark.parametrize("size", [0, 7, 100000])
def test_launch_rejects_invalid_disk_size(ec2, size):
    with pytest.raises(ValueError):
        launch(ec2, ssd_gb=size)


def test_transient_launch_error_becomes_launch_unavailable():
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    ec2.run_instances.side_effect = client_error("RequestLimitExceeded")
    service = Ec2InstanceService("alice", client=ec2)
    with pytest.raises(LaunchUnavailable):
        service.launch(resource_id=uuid4(), name="vm", ssd_gb=8, request_id="t", os_name="ubuntu")


def test_non_transient_launch_error_propagates():
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    ec2.run_instances.side_effect = client_error("UnauthorizedOperation")
    service = Ec2InstanceService("alice", client=ec2)
    with pytest.raises(ClientError):
        service.launch(resource_id=uuid4(), name="vm", ssd_gb=8, request_id="t", os_name="ubuntu")


def test_incorrect_state_becomes_instance_state_error(monkeypatch):
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    ec2.start_instances.side_effect = client_error("IncorrectInstanceState")
    service = Ec2InstanceService("alice", client=ec2)
    monkeypatch.setattr(service, "_find", lambda rid=None: [{"InstanceId": "i-123"}])
    with pytest.raises(InstanceStateError):
        service.submit_action(uuid4(), "start")


@pytest.mark.parametrize("os_name", ["ubuntu", "Ubuntu", "windows", "WINDOWS"])
def test_supported_os_launches(os_name):
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    service = Ec2InstanceService("alice", client=ec2)
    service.launch(resource_id=uuid4(), name="vm", ssd_gb=30, request_id="t", os_name=os_name)
    kwargs = ec2.run_instances.call_args.kwargs
    assert kwargs["ImageId"].startswith("resolve:ssm:")
    assert ("canonical/ubuntu" in kwargs["ImageId"]) == (os_name.lower() == "ubuntu")
    assert ("windows" in kwargs["ImageId"].lower()) == (os_name.lower() == "windows")


@pytest.mark.parametrize("os_name", ["amazon-linux", "linux", "debian", "macos", "", "   ", None])
def test_unsupported_os_is_rejected_without_calling_ec2(os_name):
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    service = Ec2InstanceService("alice", client=ec2)
    with pytest.raises(UnsupportedOS):
        service.launch(resource_id=uuid4(), name="vm", ssd_gb=16, request_id="t", os_name=os_name)
    ec2.run_instances.assert_not_called()


def test_windows_requires_at_least_30_gb():
    ec2 = MagicMock()
    ec2.meta.region_name = "us-east-2"
    service = Ec2InstanceService("alice", client=ec2)
    with pytest.raises(ValueError):
        service.launch(resource_id=uuid4(), name="vm", ssd_gb=16, request_id="t", os_name="windows")


def test_resource_id_is_stable_per_approval():
    chat = uuid4()
    assert resource_id_for(chat, "a") == resource_id_for(chat, "a")
    assert resource_id_for(chat, "a") != resource_id_for(chat, "b")