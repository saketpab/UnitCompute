"""Persistent VM lifecycle and a stubbed EC2 loss-of-response test."""

import os
from types import SimpleNamespace
from uuid import uuid4

from botocore.exceptions import EndpointConnectionError
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from agent.mappings import OPERATING_SYSTEM_TO_IMAGE_PARAMETER
from agent.models import VMPlan
import cloud_service
from cloud_service import CloudPlanError, CloudService, CloudStateError, CloudUnavailable
from database import migrate
from persistence import PostgresStore


@pytest.fixture
def store():
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.fail("Set TEST_DATABASE_URL to a disposable PostgreSQL database")
    schema = f"test_cloud_{uuid4().hex}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    scoped_dsn = make_conninfo(dsn, options=f"-csearch_path={schema}")
    try:
        with psycopg.connect(scoped_dsn) as conn:
            assert migrate(conn) == [1, 2, 3]
        yield PostgresStore(scoped_dsn)
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def owner(store, subject):
    return store.for_owner(store.ensure_user(issuer="https://example.test/auth/v1", subject=subject))


def approved(os_name="ubuntu", **changes):
    source = {
        "region": "us-east-2",
        "image_ssm_parameter": OPERATING_SYSTEM_TO_IMAGE_PARAMETER[os_name]["image_ssm_parameter"],
        "instance_type": "t3.medium" if os_name == "windows" else "t3.small",
        "disk_gb": 40,
        "name": "Proof VM",
    }
    source.update(changes)
    return SimpleNamespace(plan=VMPlan(**source), review={
        "operating_system": os_name, "disk_gb": source["disk_gb"],
    })


def setup_launch(store, subject="alice"):
    alice = owner(store, subject)
    cid = uuid4()
    alice.create_chat(cid, "Create a VM", {"type": "approval", "question": "Approve?"})
    return alice, {"chat_id": cid, "interrupt_id": "approval-1"}


def test_simulated_lifecycle_is_real_persisted_data_with_owner_isolation(store):
    alice, key = setup_launch(store)
    bob = owner(store, "bob")
    service = CloudService(alice, "simulated")
    other = CloudService(bob, "simulated")
    saved = service.save_pending_launch(**key, launch=approved())
    assert saved.resource_id is None
    rid = service.submit_launch(**key, request_id="untrusted-or-legacy-token")
    assert service.submit_launch(**key, request_id="different") == rid
    assert service.get_launch(**key).resource_id == rid
    assert other.get_launch(**key) is None and other.list_instances() == []
    assert not other.submit_action(rid, "terminate")
    restarted = CloudService(PostgresStore(store.dsn).for_owner(alice.owner_id), "simulated")
    [instance] = restarted.list_instances()
    assert (instance.provider, instance.simulated, instance.storage_gb, instance.status) == (
        "simulated", True, 40, "running",
    )
    assert restarted.submit_action(rid, "stop")
    assert service.list_instances()[0].status == "stopped"
    with pytest.raises(CloudStateError):
        service.submit_action(rid, "reboot")
    assert service.submit_action(rid, "start")
    assert service.submit_action(rid, "reboot")
    assert service.list_instances()[0].status == "running"
    assert service.submit_action(rid, "terminate")
    assert restarted.list_instances() == []
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT status, approved_config->>'disk_gb' FROM resources").fetchall() == [
            ("terminated", "40"),
        ]


@pytest.mark.parametrize("os_name", ["ubuntu", "windows"])
def test_aws_reconciles_an_ambiguous_response_and_preserves_the_approved_plan(store, monkeypatch, os_name):
    alice, key = setup_launch(store)
    network = {"subnet_id": "subnet-0123456789abcdef0", "security_group_id": "sg-0123456789abcdef0"}
    service = CloudService(alice, "aws", "123456789012", {"us-east-2": network})
    native = "i-0123456789abcdef0"

    class FakeEC2:
        instance = None
        launch_calls = []
        stop_calls = []

        def describe_images(self, **kwargs):
            assert kwargs == {"ImageIds": ["ami-0123456789abcdef0"]}
            return {"Images": [{"RootDeviceName": "/dev/sda1", "BlockDeviceMappings": [
                {"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 8}},
            ]}]}

        def get_paginator(self, operation):
            assert operation == "describe_instances"
            return self

        def paginate(self, **kwargs):
            assert kwargs["Filters"] == [{"Name": "client-token", "Values": [stored.request_id]}]
            yield self.describe_instances(InstanceIds=[native])

        def describe_instances(self, **kwargs):
            assert kwargs == {"InstanceIds": [native]}
            return {"Reservations": [{"Instances": [self.instance]}] if self.instance else []}

        def run_instances(self, **kwargs):
            self.launch_calls.append(kwargs)
            self.instance = {
                "InstanceId": native, "State": {"Name": "running"},
                "Tags": kwargs["TagSpecifications"][0]["Tags"],
            }
            raise EndpointConnectionError(endpoint_url="https://example.test/stub")

        def stop_instances(self, **kwargs):
            self.stop_calls.append(kwargs)
            self.instance["State"]["Name"] = "stopping"

    class FakeSSM:
        calls = []

        def get_parameter(self, **kwargs):
            self.calls.append(kwargs)
            return {"Parameter": {"Value": "ami-0123456789abcdef0"}}

    ec2, ssm = FakeEC2(), FakeSSM()

    def clients(account, region):
        assert (account, region) == ("123456789012", "us-east-2")
        return ec2, ssm

    monkeypatch.setattr(cloud_service, "_aws_clients", clients)
    both = approved(os_name, **network)
    stored = service.save_pending_launch(**key, launch=both)
    with pytest.raises(CloudUnavailable):
        service.submit_launch(**key, request_id="caller-cannot-replace-token")
    assert service.get_launch(**key).resource_id is None
    changed_net = {"us-east-2": {**network, "security_group_id": "sg-11111111111111111"}}
    changed_service = CloudService(alice, "aws", "123456789012", changed_net)
    with pytest.raises(CloudPlanError):
        changed_service.submit_launch(**key, request_id="changed")
    rid = service.submit_launch(**key, request_id="changed")
    assert len(ec2.launch_calls) == 1
    assert ssm.calls == [{"Name": both.plan.image_ssm_parameter}]
    [sent] = ec2.launch_calls
    assert sent["ClientToken"] == stored.request_id
    assert sent["ImageId"] == "ami-0123456789abcdef0"
    assert sent["InstanceType"] == both.plan.instance_type
    assert sent["NetworkInterfaces"][0] == {
        "DeviceIndex": 0, "SubnetId": network["subnet_id"], "Groups": [network["security_group_id"]],
        "AssociatePublicIpAddress": False, "DeleteOnTermination": True,
    }
    assert sent["BlockDeviceMappings"][0]["Ebs"]["VolumeSize"] == both.plan.disk_gb
    with psycopg.connect(store.dsn) as conn:
        assert conn.execute("SELECT provider_resource_id FROM resources").fetchall() == [(native,)]
    [instance] = service.list_instances()
    assert instance.id == rid and not instance.simulated
    assert service.submit_action(rid, "stop")
    assert ec2.stop_calls == [{"InstanceIds": [native]}]
    assert service.list_instances()[0].status == "stopping"
    ec2.instance["Tags"] = [{"Key": "Name", "Value": "incorrect ownership"}]
    with pytest.raises(CloudUnavailable):
        service.submit_action(rid, "start")
    with pytest.raises(CloudUnavailable):
        CloudService(alice, "simulated").get_launch(**key)


def test_policy_rejects_unsupported_plans_before_cloud_io(store):
    alice, key = setup_launch(store)
    network = {"subnet_id": "subnet-0123456789abcdef0", "security_group_id": "sg-0123456789abcdef0"}
    service = CloudService(alice, "aws", "123456789012", {"us-east-2": network})
    for invalid in (
        approved(region="us-east-1"),
        approved(subnet_id="subnet-11111111111111111"),
        approved(security_group_id="sg-11111111111111111"),
        approved("windows", instance_type="t3.micro"),
        approved("windows", instance_type="t3.medium", disk_gb=29),
        approved(image_ssm_parameter="/unreviewed-image"),
    ):
        with pytest.raises(CloudPlanError):
            service.save_pending_launch(**key, launch=invalid)
        assert service.get_launch(**key) is None


def test_cloud_config_is_explicit_and_fails_closed(monkeypatch):
    monkeypatch.delenv("UNICOMPUTE_CLOUD_MODE", raising=False)
    assert cloud_service.get_cloud_service(None) is None
    monkeypatch.setenv("UNICOMPUTE_CLOUD_MODE", "aws")
    monkeypatch.delenv("UNICOMPUTE_AWS_ACCOUNT_ID", raising=False)
    with pytest.raises(CloudUnavailable):
        cloud_service.get_cloud_service(object())
