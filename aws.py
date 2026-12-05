"""EC2-backed instance management for UniCompute."""

import logging
import os
from dataclasses import dataclass
from functools import lru_cache
from uuid import NAMESPACE_URL, UUID, uuid5

import boto3
import dotenv
from botocore.config import Config
from botocore.exceptions import ClientError

log = logging.getLogger(__name__)

# Tags are how we map a UniCompute UUID and an owner onto an EC2 instance.
TAG_RESOURCE = "unicompute:resource-id"
TAG_OWNER = "unicompute:owner"

MAX_SSD_GB = 1024  # platform policy, adjust as needed


@dataclass(frozen=True)
class OsImage:
    ami_param: str  # EC2 resolves this SSM parameter to the latest AMI at launch time
    min_ssd_gb: int
    default_instance_type: str


# The only operating systems users can request.
SUPPORTED_OS = {
    "ubuntu": OsImage(
        "resolve:ssm:/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id",
        min_ssd_gb=8,
        default_instance_type="t3.micro",
    ),
    "windows": OsImage(
        "resolve:ssm:/aws/service/ami-windows-latest/Windows_Server-2022-English-Full-Base",
        min_ssd_gb=30,  # Windows images need at least 30 GB
        default_instance_type="t3.medium",  # t3.micro is too small to be usable
    ),
}

ACTIVE_STATES = ["pending", "running", "stopping", "stopped", "shutting-down"]
TRANSIENT_CODES = {
    "RequestLimitExceeded", "Throttling", "Unavailable", "ServiceUnavailable",
    "InternalError", "InsufficientInstanceCapacity",
}
ACTION_CALLS = {
    "start": "start_instances",
    "stop": "stop_instances",
    "reboot": "reboot_instances",
    "terminate": "terminate_instances",
}


class LaunchUnavailable(Exception):
    """A launch failed for a temporary reason; retry the same approval."""


class UnsupportedOS(ValueError):
    """The requested operating system is not Ubuntu or Windows."""


class InstanceStateError(Exception):
    """The instance's current state does not allow the requested action."""


@dataclass(frozen=True)
class Instance:
    """Fields shown on the dashboard."""
    id: UUID
    name: str
    region: str
    status: str
    vcpus: int | None
    memory_mib: int | None
    storage_gb: int


@lru_cache(maxsize=1)
def get_ec2_client():
    """Create the EC2 client on first use so importing this module never touches AWS."""
    dotenv.load_dotenv()  # local .env only; does not override real environment variables
    session = boto3.Session(
        profile_name=os.getenv("UNICOMPUTE_AWS_PROFILE"),  # unset in production -> IAM role
        region_name=os.getenv("AWS_REGION", "us-east-2"),
    )
    return session.client("ec2", config=Config(retries={"mode": "standard", "max_attempts": 5}))


def resource_id_for(chat_id: UUID, interrupt_id: str) -> UUID:
    """Derive a stable resource ID per approval so launch retries return the same UUID."""
    return uuid5(NAMESPACE_URL, f"unicompute:{chat_id}:{interrupt_id}")


def _tag(instance: dict, key: str) -> str | None:
    return next((t["Value"] for t in instance.get("Tags", []) if t["Key"] == key), None)


def _chunks(items: list, size: int = 100):
    for start in range(0, len(items), size):
        yield items[start:start + size]


# Instance type specs never change, so cache them for the life of the process.
_TYPE_SPECS: dict[str, tuple[int, int]] = {}  # type -> (vCPUs, MiB)


class Ec2InstanceService:
    """Implements the API's InstanceService, scoped to a single user."""

    def __init__(self, owner_id: str, client=None):
        self.owner_id = owner_id
        self.ec2 = client or get_ec2_client()
        self.region = self.ec2.meta.region_name

    def _find(self, resource_id: UUID | None = None) -> list[dict]:
        """Return this owner's non-terminated instances, optionally just one."""
        filters = [
            {"Name": f"tag:{TAG_OWNER}", "Values": [self.owner_id]},
            {"Name": "instance-state-name", "Values": ACTIVE_STATES},
        ]
        if resource_id is not None:
            filters.append({"Name": f"tag:{TAG_RESOURCE}", "Values": [str(resource_id)]})
        found = []
        for page in self.ec2.get_paginator("describe_instances").paginate(Filters=filters):
            for reservation in page["Reservations"]:
                found.extend(reservation["Instances"])
        return found

    def _type_specs(self, types: set[str]) -> dict[str, tuple[int, int]]:
        """Look up (vCPUs, MiB) for instance types, calling EC2 only for uncached ones."""
        missing = [t for t in types if t not in _TYPE_SPECS]
        for chunk in _chunks(missing):
            for page in self.ec2.get_paginator("describe_instance_types").paginate(InstanceTypes=chunk):
                for spec in page["InstanceTypes"]:
                    _TYPE_SPECS[spec["InstanceType"]] = (
                        spec["VCpuInfo"]["DefaultVCpus"], spec["MemoryInfo"]["SizeInMiB"],
                    )
        return {t: _TYPE_SPECS[t] for t in types if t in _TYPE_SPECS}

    def _volume_sizes(self, volume_ids: list[str]) -> dict[str, int]:
        """Look up EBS sizes in GiB in batches (a filter ignores volumes that no longer exist)."""
        sizes = {}
        for chunk in _chunks(volume_ids):
            filters = [{"Name": "volume-id", "Values": chunk}]
            for page in self.ec2.get_paginator("describe_volumes").paginate(Filters=filters):
                for volume in page["Volumes"]:
                    sizes[volume["VolumeId"]] = volume["Size"]
        return sizes

    def list_instances(self) -> list[Instance]:
        found = [i for i in self._find() if _tag(i, TAG_RESOURCE) is not None]
        specs = self._type_specs({i["InstanceType"] for i in found})
        volume_ids = [
            m["Ebs"]["VolumeId"]
            for i in found for m in i.get("BlockDeviceMappings", []) if "Ebs" in m
        ]
        sizes = self._volume_sizes(volume_ids)

        summaries = []
        for item in found:
            vcpus, memory_mib = specs.get(item["InstanceType"], (None, None))
            storage_gb = sum(
                sizes.get(m["Ebs"]["VolumeId"], 0)
                for m in item.get("BlockDeviceMappings", []) if "Ebs" in m
            )
            summaries.append(Instance(
                id=UUID(_tag(item, TAG_RESOURCE)),
                name=_tag(item, "Name") or item["InstanceId"],
                region=self.region,
                status=item["State"]["Name"],
                vcpus=vcpus,
                memory_mib=memory_mib,
                storage_gb=storage_gb,
            ))
        return summaries

    def submit_action(self, instance_id: UUID, action: str) -> bool:
        """Return False if the instance doesn't exist or isn't owned by this user."""
        found = self._find(instance_id)
        if not found:
            return False
        ec2_id = found[0]["InstanceId"]
        try:
            getattr(self.ec2, ACTION_CALLS[action])(InstanceIds=[ec2_id])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "IncorrectInstanceState":
                raise InstanceStateError(f"Cannot {action} an instance in its current state.") from exc
            raise
        log.info("Submitted %s for %s (%s)", action, instance_id, ec2_id)
        return True

    def launch(
        self, *, resource_id: UUID, name: str, ssd_gb: int, request_id: str,
        os_name: str, instance_type: str | None = None,
    ) -> UUID:
        """Launch an Ubuntu or Windows instance; any other OS raises UnsupportedOS.

        request_id is the EC2 ClientToken, so retries never duplicate the instance.
        """
        image = SUPPORTED_OS.get(os_name.strip().lower()) if isinstance(os_name, str) else None
        if image is None:
            raise UnsupportedOS(f"Unsupported OS {os_name!r}. Supported: {', '.join(SUPPORTED_OS)}.")
        if not image.min_ssd_gb <= ssd_gb <= MAX_SSD_GB:
            raise ValueError(f"ssd_gb must be between {image.min_ssd_gb} and {MAX_SSD_GB} for {os_name}.")
        tags = [
            {"Key": "Name", "Value": name},
            {"Key": TAG_RESOURCE, "Value": str(resource_id)},
            {"Key": TAG_OWNER, "Value": self.owner_id},
        ]
        params = {
            "ImageId": image.ami_param,
            "InstanceType": instance_type or image.default_instance_type,
            "MinCount": 1,
            "MaxCount": 1,
            "ClientToken": request_id,
            "MetadataOptions": {"HttpTokens": "required"},  # require IMDSv2
            "BlockDeviceMappings": [{
                "DeviceName": "/dev/sda1",
                "Ebs": {"VolumeSize": ssd_gb, "VolumeType": "gp3",
                        "DeleteOnTermination": True, "Encrypted": True},
            }],
            "TagSpecifications": [
                {"ResourceType": "instance", "Tags": tags},
                {"ResourceType": "volume", "Tags": tags},
            ],
        }
        if key_name := os.getenv("AWS_EC2_KEYNAME"):
            params["KeyName"] = key_name
        if group_id := os.getenv("AWS_EC2_SECURITY_GROUP_ID"):
            params["SecurityGroupIds"] = [group_id]
        try:
            self.ec2.run_instances(**params)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in TRANSIENT_CODES:
                raise LaunchUnavailable("EC2 launch temporarily unavailable.") from exc
            raise
        log.info("Launched %s for owner %s", resource_id, self.owner_id)
        return resource_id