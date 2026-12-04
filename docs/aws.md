# Instance service

`aws.py` manages EC2 instances for UniCompute. It implements the API's `InstanceService` interface and is scoped to one user.

## How it works

Each instance is tagged when launched:

| Tag | Purpose |
|---|---|
| `unicompute:resource-id` | UniCompute UUID used by the API |
| `unicompute:owner` | User who owns the instance |
| `Name` | Display name |

Every query filters on the owner tag, so users only see and control their own instances. Terminated instances are excluded.

## Usage

```python
from aws import Ec2InstanceService

service = Ec2InstanceService(owner_id="user-123")
service.list_instances()                      # -> list[Instance]
service.submit_action(resource_id, "stop")    # start | stop | reboot | terminate
service.launch(resource_id=..., name="web", ssd_gb=16, request_id="...")
```

| Method | Behavior |
|---|---|
| `list_instances()` | Returns `id`, `name`, `region`, `status`, `vcpus`, `memory_mib`, `storage_gb`. Uses batched lookups, and instance type specs are cached. |
| `submit_action(id, action)` | Returns `False` if the instance is unknown or not owned by the user. Raises `InstanceStateError` if the state doesn't allow the action. |
| `launch(...)` | Uses `request_id` as the EC2 `ClientToken`, so retries don't create duplicates. Disk size must be 8 to 1024 GB. Raises `LaunchUnavailable` on temporary EC2 errors. |
| `resource_id_for(chat_id, interrupt_id)` | Gives a stable UUID for one approval. |

## Configuration

| Variable | Notes |
|---|---|
| `UNICOMPUTE_AWS_PROFILE` | Local only. Leave unset in production to use the IAM role. |
| `AWS_REGION` | Defaults to `us-east-2`. |
| `AWS_EC2_KEYNAME` | Optional key pair. |
| `AWS_EC2_SECURITY_GROUP_ID` | Optional security group. |

The AWS client is created on first use, so importing the module never contacts AWS.

## IAM permissions

`ec2:RunInstances`, `ec2:CreateTags`, `ec2:DescribeInstances`, `ec2:DescribeInstanceTypes`, `ec2:DescribeVolumes`, `ec2:StartInstances`, `ec2:StopInstances`, `ec2:RebootInstances`, `ec2:TerminateInstances`, and `ssm:GetParameters` (AMI lookup).

## Tests

`test_aws.py` uses [moto](https://github.com/getmoto/moto) to fake EC2, so no AWS account is needed.

```
pip install "moto[ec2,ssm]" pytest
python -m pytest -q test_aws.py
```

It covers listing with specs, owner isolation, the stop/start/terminate lifecycle, disk size validation, error mapping (`LaunchUnavailable`, `InstanceStateError`), and stable resource IDs.

**Limitation:** moto doesn't emulate `ClientToken` deduplication. The tests only check that the token is sent. Verify real idempotency against a dev AWS account.