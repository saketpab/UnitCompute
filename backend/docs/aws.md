# EC2 integration

FastAPI resolves the signed-in user through Supabase Auth. PostgreSQL owns the
approval, resource UUID, EC2 instance ID, and last observed state. The EC2
adapter checks the stored account and region, then verifies both ownership tags
before reading or acting on that instance. It never treats a tag search as the
application's resource inventory.

Set `UNICOMPUTE_CLOUD_MODE=aws` only on a reviewed deployment. Set
`UNICOMPUTE_AWS_ACCOUNT_ID` to the expected account and
`UNICOMPUTE_AWS_NETWORKS` to a per-region map with an approved private
`subnet_id` and `security_group_id`. Use a scoped IAM role in deployment or
set `UNICOMPUTE_AWS_PROFILE` for a named local profile. Without a cloud mode,
approvals save a plan but cannot launch. Use `simulated` to exercise the same
API and database without contacting AWS.

The adapter uses the approved OS, size, and disk. Launches have no public IPv4,
require IMDSv2, use standard CPU credits, and encrypt and delete the root volume
on termination. A saved EC2 ClientToken identifies retry attempts. A
`202` lifecycle response means the provider accepted an action, not that it
finished. Poll the instance endpoint to refresh the database state; a terminated
instance drops out of the list but its record is retained.

## Sandbox smoke gate

Use only a confirmed sandbox account and allowlisted subnet/security group.
Use one disposable Ubuntu t3.micro with the smallest supported root disk.
Before launch, confirm credentials and region, permissions, current pricing,
and that termination and readback are possible. Set a fixed cleanup deadline
and record the exact request token and unique resource tag before launch; do
not submit a different approval if the first response is lost.

1. Approve through FastAPI, then verify the EC2 instance ID and same ID in
   PostgreSQL. Replay the approval and verify there is still only one instance.
2. Verify another test account cannot read or act on the resource. Restart the
   API and verify the owner can still list it.
3. Stop, start, reboot and finally terminate through FastAPI. Wait for EC2 to
   report each observable state and poll FastAPI so PostgreSQL catches up.
4. In cleanup (including on error), terminate only this test instance and
   confirm it is terminated, its root volume is gone, and its final database
   row still contains the same instance ID and `terminated` state. If an API
   response was lost, use the exact request token and tags to find and clean up
   only this run's instance. Never launch a second VM to recover a timeout.
