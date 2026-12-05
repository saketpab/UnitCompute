"""Owner-scoped VM lifecycle with a persistent simulator and an opt-in EC2 adapter."""

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg.types.json import Jsonb

from agent.mappings import OPERATING_SYSTEM_TO_IMAGE_PARAMETER
from database import connect
from persistence import ChatNotFound, OwnerStore, StoredLaunch


class CloudUnavailable(Exception):
    """The provider cannot safely accept or confirm this operation."""


class CloudPlanError(Exception):
    """The approved plan does not fit the configured provider policy."""


class CloudStateError(Exception):
    """The requested lifecycle action is not valid in the current state."""


_SIZES = {"t3.micro": (2, 1), "t3.small": (2, 2), "t3.medium": (2, 4)}
_OS_BY_IMAGE = {
    entry["image_ssm_parameter"]: operating_system
    for operating_system, entry in OPERATING_SYSTEM_TO_IMAGE_PARAMETER.items()
}
_OWNER = "unicompute:owner"
_RESOURCE = "unicompute:resource-id"
_ACTIONS = {
    "start": ({"stopped"}, "running"),
    "stop": ({"running"}, "stopped"),
    "reboot": ({"running"}, "running"),
    "terminate": ({"pending", "running", "stopping", "stopped"}, "terminated"),
}
_EC2_METHODS = {
    "start": "start_instances",
    "stop": "stop_instances",
    "reboot": "reboot_instances",
    "terminate": "terminate_instances",
}
_NATIVE_ID = re.compile(r"i-[0-9a-f]{8,17}")
_REGION = re.compile(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+")
_SUBNET = re.compile(r"subnet-[0-9a-f]{8,17}")
_GROUP = re.compile(r"sg-[0-9a-f]{8,17}")


@dataclass(frozen=True)
class Instance:
    id: UUID
    name: str
    region: str
    status: str
    provider: str
    simulated: bool
    operating_system: str
    vcpus: int
    memory_mib: int
    storage_gb: int


@dataclass(frozen=True)
class CloudService:
    owner: OwnerStore
    mode: str
    aws_account: str | None = None
    networks: dict | None = None

    @property
    def account(self) -> str:
        return self.aws_account if self.mode == "aws" else "unicompute-simulator"

    def get_launch(self, *, chat_id: UUID, interrupt_id: str) -> StoredLaunch | None:
        with connect(self.owner.dsn) as conn:
            mode = conn.execute(
                """SELECT provider_mode, provider_request->>'account_scope'
                   FROM chat_launches WHERE chat_id=%s AND user_id=%s AND interrupt_id=%s""",
                (chat_id, self.owner.owner_id, interrupt_id),
            ).fetchone()
        if mode is None:
            return None
        if mode[0] is not None and mode != (self.mode, self.account):
            raise CloudUnavailable("This approval belongs to a different provider configuration.")
        return self.owner.get_launch(chat_id=chat_id, interrupt_id=interrupt_id)

    def save_pending_launch(self, *, chat_id: UUID, interrupt_id: str, launch) -> StoredLaunch:
        self._approved_shape(launch.plan)
        return self.owner.save_pending_launch(
            chat_id=chat_id, interrupt_id=interrupt_id, plan=launch.plan, review=launch.review,
        )

    def _approved_shape(self, plan) -> str:
        operating_system = _OS_BY_IMAGE.get(plan.image_ssm_parameter)
        if (operating_system is None or plan.instance_type not in _SIZES
                or not _REGION.fullmatch(plan.region) or not 8 <= plan.disk_gb <= 100
                or not plan.name.strip() or len(plan.name) > 128):
            raise CloudPlanError("Unsupported approved VM configuration.")
        if operating_system == "windows" and (plan.disk_gb < 30 or plan.instance_type != "t3.medium"):
            raise CloudPlanError("Windows requires a large instance and at least 30 GB of storage.")
        if self.mode == "aws":
            network = (self.networks or {}).get(plan.region)
            if not network:
                raise CloudPlanError("This AWS region has no approved deployment network.")
            if plan.subnet_id and plan.subnet_id != network["subnet_id"]:
                raise CloudPlanError("The approved subnet is not available.")
            if plan.security_group_id and plan.security_group_id != network["security_group_id"]:
                raise CloudPlanError("The approved security group is not available.")
        return operating_system

    def _aws_prepare(self, plan, launch: StoredLaunch, item_id: UUID) -> dict:
        ec2, ssm = _aws_clients(self.account, plan.region)
        network = self.networks[plan.region]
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
            {"Key": _OWNER, "Value": str(self.owner.owner_id)},
            {"Key": _RESOURCE, "Value": str(item_id)},
        ]
        return {
            "ImageId": ami,
            "InstanceType": plan.instance_type,
            "MinCount": 1,
            "MaxCount": 1,
            "ClientToken": launch.request_id,
            "MetadataOptions": {"HttpTokens": "required"},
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

    def submit_launch(self, *, chat_id: UUID, interrupt_id: str, request_id: str) -> UUID:
        # The database-generated token is authoritative; API callers cannot replace it.
        launch = self.get_launch(chat_id=chat_id, interrupt_id=interrupt_id)
        if launch is None:
            raise ChatNotFound()
        if launch.resource_id is not None:
            return launch.resource_id
        item_id = uuid5(NAMESPACE_URL, f"unicompute:resource:{chat_id}:{interrupt_id}")
        plan = launch.plan
        operating_system = self._approved_shape(plan)
        with connect(self.owner.dsn) as conn:
            existing = conn.execute(
                """SELECT provider_mode, provider_request, prepared_at, resource_id
                   FROM chat_launches WHERE chat_id=%s AND user_id=%s AND interrupt_id=%s
                   FOR UPDATE""",
                (chat_id, self.owner.owner_id, interrupt_id),
            ).fetchone()
            if existing is None:
                raise ChatNotFound()
            mode, prepared, prepared_at, resource_id = existing
            if mode is not None and (mode != self.mode or prepared["account_scope"] != self.account):
                raise CloudUnavailable("This approval belongs to a different provider configuration.")
            if resource_id is not None:
                return resource_id
            if mode is None:
                try:
                    params = self._aws_prepare(plan, launch, item_id) if self.mode == "aws" else {}
                except _boto_errors() as exc:
                    raise CloudUnavailable("AWS could not prepare the approved launch.") from exc
                prepared = {"account_scope": self.account, "parameters": params}
                prepared_at = conn.execute(
                    """UPDATE chat_launches SET provider_mode=%s, provider_request=%s,
                       prepared_at=clock_timestamp() WHERE chat_id=%s AND user_id=%s
                       AND interrupt_id=%s RETURNING prepared_at""",
                    (self.mode, Jsonb(prepared), chat_id, self.owner.owner_id, interrupt_id),
                ).fetchone()[0]

        native_id, status = f"sim-{item_id.hex}", "running"
        if self.mode == "aws":
            params = prepared["parameters"]
            [interface] = params["NetworkInterfaces"]
            network = self.networks[plan.region]
            if (interface["SubnetId"] != network["subnet_id"]
                    or interface["Groups"] != [network["security_group_id"]]):
                raise CloudUnavailable("The saved AWS network is no longer approved.")
            native_id, status = self._aws_submit(item_id, plan.region, params, prepared_at)

        with connect(self.owner.dsn) as conn:
            current = conn.execute(
                """SELECT resource_id FROM chat_launches
                   WHERE chat_id=%s AND user_id=%s AND interrupt_id=%s FOR UPDATE""",
                (chat_id, self.owner.owner_id, interrupt_id),
            ).fetchone()
            if current is None:
                raise ChatNotFound()
            if current[0] is not None:
                return current[0]
            vcpus, memory_gb = _SIZES[plan.instance_type]
            conn.execute(
                """INSERT INTO resources
                   (id, user_id, chat_id, name, provider, account_scope, native_type,
                    provider_resource_id, region, os, cpu_count, memory_gb, storage_gb,
                    status, approved_config, approved_at)
                   VALUES (%s,%s,%s,%s,%s,%s,'compute:instance',%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (item_id, self.owner.owner_id, chat_id, plan.name, self.mode, self.account,
                 native_id, plan.region, operating_system, vcpus, memory_gb, plan.disk_gb,
                 status, Jsonb(plan.model_dump(mode="json")), prepared_at),
            )
            conn.execute(
                """UPDATE chat_launches SET resource_id=%s, accepted_at=clock_timestamp()
                   WHERE chat_id=%s AND user_id=%s AND interrupt_id=%s""",
                (item_id, chat_id, self.owner.owner_id, interrupt_id),
            )
        return item_id

    def _aws_submit(self, item_id, region, params, prepared_at) -> tuple[str, str]:
        try:
            ec2, _ = _aws_clients(self.account, region)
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
                _verify_instance(instance, self.owner.owner_id, item_id)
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

    def list_instances(self) -> list[Instance]:
        with connect(self.owner.dsn) as conn:
            rows = conn.execute(
                """SELECT id, name, region, status, os, cpu_count, memory_gb, storage_gb,
                          provider_resource_id
                   FROM resources WHERE user_id=%s AND provider=%s AND account_scope=%s
                   AND native_type='compute:instance' AND status <> 'terminated'
                   ORDER BY created_at DESC, id""",
                (self.owner.owner_id, self.mode, self.account),
            ).fetchall()
            instances = []
            for item in rows:
                item_id, name, region, status, operating_system, cpu, mem, disk, native_id = item
                if self.mode == "aws":
                    _, instance = self._aws_lookup(item_id, region, native_id)
                    state = instance["State"]["Name"]
                    if state != status:
                        # Avoid replacing a concurrent lifecycle write with this older observation.
                        conn.execute(
                            """UPDATE resources SET status=%s, updated_at=clock_timestamp()
                               WHERE id=%s AND user_id=%s AND status=%s""",
                            (state, item_id, self.owner.owner_id, status),
                        )
                    status = state
                if status != "terminated":
                    instances.append(Instance(
                        item_id, name, region, status, self.mode, self.mode == "simulated",
                        operating_system, cpu, int(mem * 1024), int(disk),
                    ))
            return instances

    def _aws_lookup(self, item_id, region, native_id):
        if not native_id or not _NATIVE_ID.fullmatch(native_id):
            raise CloudUnavailable("This VM has no valid AWS identity.")
        try:
            ec2, _ = _aws_clients(self.account, region)
            [reservation] = ec2.describe_instances(InstanceIds=[native_id])["Reservations"]
            [instance] = reservation["Instances"]
            if instance["InstanceId"] != native_id:
                raise CloudUnavailable("AWS returned an unexpected instance identity.")
            _verify_instance(instance, self.owner.owner_id, item_id)
            return ec2, instance
        except _boto_errors() as exc:
            raise CloudUnavailable("AWS could not confirm this VM.") from exc
        except (KeyError, ValueError, TypeError) as exc:
            raise CloudUnavailable("AWS returned ambiguous instance information.") from exc

    def submit_action(self, instance_id: UUID, action: str) -> bool:
        if action not in _ACTIONS:
            raise CloudStateError("Unsupported VM action.")
        with connect(self.owner.dsn) as conn:
            instance = conn.execute(
                """SELECT region, provider_resource_id, status FROM resources
                   WHERE id=%s AND user_id=%s AND provider=%s AND account_scope=%s
                   AND native_type='compute:instance' FOR UPDATE""",
                (instance_id, self.owner.owner_id, self.mode, self.account),
            ).fetchone()
            if instance is None or instance[2] == "terminated":
                return False
            region, native_id, status = instance
            allowed, target = _ACTIONS[action]
            if self.mode == "aws":
                ec2, info = self._aws_lookup(instance_id, region, native_id)
                status = info["State"]["Name"]
                submitted = {
                    "start": {"pending", "running"},
                    "stop": {"stopping", "stopped"},
                    "terminate": {"shutting-down", "terminated"},
                    "reboot": set(),
                }[action]
                if status not in submitted:
                    if status not in allowed:
                        raise CloudStateError("The VM cannot perform this action in its current state.")
                    try:
                        getattr(ec2, _EC2_METHODS[action])(InstanceIds=[native_id])
                    except _boto_errors() as exc:
                        if getattr(exc, "response", {}).get("Error", {}).get("Code") == "IncorrectInstanceState":
                            raise CloudStateError("The VM changed state before AWS accepted the action.") from exc
                        raise CloudUnavailable("AWS did not confirm the VM action.") from exc
                    target = {"start": "pending", "stop": "stopping", "terminate": "shutting-down",
                              "reboot": "running"}[action]
                else:
                    target = status
            elif status not in allowed:
                raise CloudStateError("The VM cannot perform this action in its current state.")
            conn.execute(
                """UPDATE resources SET status=%s, updated_at=clock_timestamp()
                   WHERE id=%s AND user_id=%s""",
                (target, instance_id, self.owner.owner_id),
            )
            return True


def _verify_instance(instance, owner_id, resource_id) -> None:
    tags = {entry["Key"]: entry["Value"] for entry in instance.get("Tags", [])}
    if tags.get(_OWNER) != str(owner_id) or tags.get(_RESOURCE) != str(resource_id):
        raise CloudUnavailable("AWS instance ownership could not be verified.")


def _boto_errors():
    from botocore.exceptions import BotoCoreError, ClientError
    return BotoCoreError, ClientError


@lru_cache(maxsize=16)
def _aws_clients(account: str, region: str):
    import boto3
    from botocore.config import Config

    config = Config(connect_timeout=5, read_timeout=10, retries={"mode": "standard", "max_attempts": 3})
    session = boto3.Session(region_name=region)
    actual = session.client("sts", config=config).get_caller_identity()["Account"]
    if actual != account:
        raise CloudUnavailable("AWS credentials do not match the configured account.")
    return session.client("ec2", config=config), session.client("ssm", config=config)


def get_cloud_service(owner: OwnerStore | None) -> CloudService | None:
    mode = os.getenv("UNICOMPUTE_CLOUD_MODE", "")
    if not mode:
        return None
    if mode not in {"aws", "simulated"}:
        raise CloudUnavailable("Unknown cloud provider mode.")
    if owner is None:
        return None
    if mode == "simulated":
        return CloudService(owner, mode)
    account = os.getenv("UNICOMPUTE_AWS_ACCOUNT_ID", "")
    try:
        networks = json.loads(os.getenv("UNICOMPUTE_AWS_NETWORKS", "{}"))
        valid = isinstance(networks, dict) and networks and all(
            isinstance(key, str) and _REGION.fullmatch(key)
            and isinstance(net, dict) and set(net) == {"subnet_id", "security_group_id"}
            and isinstance(net["subnet_id"], str) and _SUBNET.fullmatch(net["subnet_id"])
            and isinstance(net["security_group_id"], str) and _GROUP.fullmatch(net["security_group_id"])
            for key, net in networks.items()
        )
    except (ValueError, TypeError):
        valid = False
    if not re.fullmatch(r"[0-9]{12}", account) or not valid:
        raise CloudUnavailable("AWS requires an account and approved per-region private network settings.")
    return CloudService(owner, mode, account, networks)
