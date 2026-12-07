"""Owner-scoped VM lifecycle with a persistent simulator and an opt-in EC2 adapter."""

from dataclasses import dataclass
import json
import os
import re
from uuid import NAMESPACE_URL, UUID, uuid5

from psycopg.types.json import Jsonb

from agent.mappings import OPERATING_SYSTEM_TO_IMAGE_PARAMETER
from aws import CloudPlanError, CloudStateError, CloudUnavailable, Ec2InstanceService, _aws_clients, _boto_errors
from database import connect
from persistence import ChatNotFound, OwnerStore, StoredLaunch


_SIZES = {"t3.micro": (2, 1), "t3.small": (2, 2), "t3.medium": (2, 4)}
_OS_BY_IMAGE = {
    entry["image_ssm_parameter"]: operating_system
    for operating_system, entry in OPERATING_SYSTEM_TO_IMAGE_PARAMETER.items()
}
_ACTIONS = {
    "start": ({"stopped"}, "running"),
    "stop": ({"running"}, "stopped"),
    "reboot": ({"running"}, "running"),
    "terminate": ({"pending", "running", "stopping", "stopped"}, "terminated"),
}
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

    def _ec2(self, region: str) -> Ec2InstanceService:
        try:
            ec2, ssm = _aws_clients(self.account, region)
        except _boto_errors() as exc:
            raise CloudUnavailable("AWS account or credentials could not be verified.") from exc
        return Ec2InstanceService(self.owner.owner_id, ec2, ssm, (self.networks or {}).get(region))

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
                    params = self._ec2(plan.region).prepare(plan, launch.request_id, item_id) if self.mode == "aws" else {}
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
            native_id, status = self._ec2(plan.region).launch(item_id, params, prepared_at)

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
                    instance = self._ec2(region).lookup(item_id, native_id)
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
                target = self._ec2(region).action(instance_id, native_id, action, allowed)
            elif status not in allowed:
                raise CloudStateError("The VM cannot perform this action in its current state.")
            conn.execute(
                """UPDATE resources SET status=%s, updated_at=clock_timestamp()
                   WHERE id=%s AND user_id=%s""",
                (target, instance_id, self.owner.owner_id),
            )
            return True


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
