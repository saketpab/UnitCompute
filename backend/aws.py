"""Owner-scoped EC2 adapter for the PostgreSQL-backed FastAPI service."""

from datetime import datetime, timezone
from functools import lru_cache
import os
import re
from uuid import UUID


# PR #10's provider tags and lifecycle dispatch are shared by every EC2 operation.
TAG_RESOURCE = "unicompute:resource-id"
TAG_OWNER = "unicompute:owner"
ACTION_CALLS = {
    "start": "start_instances",
    "stop": "stop_instances",
    "reboot": "reboot_instances",
    "terminate": "terminate_instances",
}
_NATIVE_ID = re.compile(r"i-[0-9a-f]{8,17}")


class CloudUnavailable(Exception):
    """The provider cannot safely accept or confirm this operation."""


class CloudPlanError(Exception):
    """The approved plan does not fit the configured provider policy."""


class CloudStateError(Exception):
    """The requested lifecycle action is not valid in the current state."""


class Ec2InstanceService:
    """PR #10's EC2 service, scoped to the database owner and approved region."""

    def __init__(self, owner_id: UUID, ec2, ssm, network: dict[str, str] | None):
        self.owner_id = str(owner_id)
        self.ec2 = ec2
        self.ssm = ssm
        self.network = network

    def prepare(self, plan, request_id: str, item_id: UUID) -> dict:
        ec2, ssm = self.ec2, self.ssm
        network = self.network
        try:
            ami = ssm.get_parameter(Name=plan.image_ssm_parameter)["Parameter"]["Value"]
            if not re.fullmatch(r"ami-[0-9a-f]{8,17}", ami):
                raise CloudUnavailable("AWS did not return a valid image ID.")
            [image] = ec2.describe_images(ImageIds=[ami])["Images"]
            root = image["RootDeviceName"]
            [root_ebs] = [
                mapping["Ebs"] for mapping in image["BlockDeviceMappings"]
                if mapping["DeviceName"] == root and "Ebs" in mapping
            ]
            if plan.disk_gb < root_ebs["VolumeSize"]:
                raise CloudPlanError("The approved disk is smaller than the image requires.")
        except (KeyError, ValueError, TypeError) as exc:
            raise CloudUnavailable("AWS image metadata is unavailable.") from exc
        tags = [
            {"Key": "Name", "Value": plan.name},
            {"Key": TAG_OWNER, "Value": self.owner_id},
            {"Key": TAG_RESOURCE, "Value": str(item_id)},
        ]
        return {
            "ImageId": ami,
            "InstanceType": plan.instance_type,
            "MinCount": 1,
            "MaxCount": 1,
            "ClientToken": request_id,
            "MetadataOptions": {"HttpTokens": "required"},
            "CreditSpecification": {"CpuCredits": "standard"},
            "NetworkInterfaces": [{
                "DeviceIndex": 0,
                "SubnetId": network["subnet_id"],
                "Groups": [network["security_group_id"]],
                "AssociatePublicIpAddress": False,
                "DeleteOnTermination": True,
            }],
            "BlockDeviceMappings": [{
                "DeviceName": root,
                "Ebs": {"VolumeSize": plan.disk_gb, "VolumeType": "gp3",
                        "DeleteOnTermination": True, "Encrypted": True},
            }],
            "TagSpecifications": [{"ResourceType": resource, "Tags": tags}
                                  for resource in ("instance", "volume")],
        }

    def launch(self, item_id: UUID, params: dict, prepared_at: datetime) -> tuple[str, str]:
        try:
            ec2 = self.ec2
            existing = [
                instance
                for page in ec2.get_paginator("describe_instances").paginate(Filters=[
                    {"Name": "client-token", "Values": [params["ClientToken"]]},
                ])
                for reservation in page["Reservations"]
                for instance in reservation["Instances"]
            ]
            if existing:
                [instance] = existing
                _verify_instance(instance, self.owner_id, item_id)
            else:
                age = (datetime.now(timezone.utc) - prepared_at).total_seconds()
                if age >= 3600:
                    raise CloudUnavailable("An old unresolved launch needs operator reconciliation.")
                [instance] = ec2.run_instances(**params)["Instances"]
            native_id = instance["InstanceId"]
            if not _NATIVE_ID.fullmatch(native_id):
                raise CloudUnavailable("AWS did not return a valid instance ID.")
            return native_id, instance["State"]["Name"]
        except _boto_errors() as exc:
            raise CloudUnavailable("AWS launch could not be confirmed. Retry the same approval.") from exc
        except (KeyError, ValueError, TypeError) as exc:
            raise CloudUnavailable("AWS returned ambiguous launch information.") from exc

    def lookup(self, item_id: UUID, native_id: str):
        if not native_id or not _NATIVE_ID.fullmatch(native_id):
            raise CloudUnavailable("This VM has no valid AWS identity.")
        try:
            ec2 = self.ec2
            [reservation] = ec2.describe_instances(InstanceIds=[native_id])["Reservations"]
            [instance] = reservation["Instances"]
            if instance["InstanceId"] != native_id:
                raise CloudUnavailable("AWS returned an unexpected instance identity.")
            _verify_instance(instance, self.owner_id, item_id)
            return instance
        except _boto_errors() as exc:
            raise CloudUnavailable("AWS could not confirm this VM.") from exc
        except (KeyError, ValueError, TypeError) as exc:
            raise CloudUnavailable("AWS returned ambiguous instance information.") from exc

    def action(self, item_id: UUID, native_id: str, action: str, allowed: set[str]) -> str:
        status = self.lookup(item_id, native_id)["State"]["Name"]
        submitted, target = {
            "start": ({"pending", "running"}, "pending"),
            "stop": ({"stopping", "stopped"}, "stopping"),
            "terminate": ({"shutting-down", "terminated"}, "shutting-down"),
            "reboot": (set(), "running"),
        }[action]
        if status in submitted:
            return status
        if status not in allowed:
            raise CloudStateError("The VM cannot perform this action in its current state.")
        try:
            getattr(self.ec2, ACTION_CALLS[action])(InstanceIds=[native_id])
        except _boto_errors() as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "IncorrectInstanceState":
                raise CloudStateError("The VM changed state before AWS accepted the action.") from exc
            raise CloudUnavailable("AWS did not confirm the VM action.") from exc
        return target


def _verify_instance(instance, owner_id, resource_id) -> None:
    tags = {entry["Key"]: entry["Value"] for entry in instance.get("Tags", [])}
    if tags.get(TAG_OWNER) != str(owner_id) or tags.get(TAG_RESOURCE) != str(resource_id):
        raise CloudUnavailable("AWS instance ownership could not be verified.")


def _boto_errors():
    from botocore.exceptions import BotoCoreError, ClientError
    return BotoCoreError, ClientError


@lru_cache(maxsize=16)
def _aws_clients(account: str, region: str):
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=5, read_timeout=10, retries={"mode": "standard", "max_attempts": 3})
    session = boto3.Session(region_name=region, profile_name=os.getenv("UNICOMPUTE_AWS_PROFILE"))
    actual = session.client("sts", config=config).get_caller_identity()["Account"]
    if actual != account:
        raise CloudUnavailable("AWS credentials do not match the configured account.")
    return session.client("ec2", config=config), session.client("ssm", config=config)
