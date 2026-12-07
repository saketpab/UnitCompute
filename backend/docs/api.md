# UniCompute FastAPI contract

FastAPI is the entry point for account creation, sessions, saved chats, and
instance operations. This guide describes the HTTP contract and does not require
a frontend checkout.

## Run the backend

Install the dependencies with `python -m pip install -r requirements.txt`. Then choose
one of these modes:

- **Authenticated backend:** configure `DATABASE_URL`, `SUPABASE_URL`,
  `SUPABASE_PUBLISHABLE_KEY`, and `GOOGLE_API_KEY` in the process environment
  (see [database setup](database.md)). Start with `python -m uvicorn api:app`.
  Authenticated mode never falls back to anonymous access.
- **Loopback demo:** if you only need to show the planning flow, leave `DATABASE_URL`
  unset, set `UNICOMPUTE_LOCAL_CHAT_DEMO=1` and `GOOGLE_API_KEY`, and start
  Uvicorn on its default loopback address. There is no persistence, login or cloud
  provisioning in this mode. Do not expose it over the network.

`GET /health` reports that the process is up, not that external services are
reachable. The interactive API docs are at `/docs`.

## Authenticate app users

This is the app login, not the team’s Supabase dashboard login. In a real deployment
serve the application over HTTPS. The frontend should send
`Authorization: Bearer <access_token>` on app-data calls.

| Endpoint | JSON body or header | Result |
| --- | --- | --- |
| `POST /api/auth/signup` | `email`, `password` | 202; check `email_confirmation_required` before expecting a session |
| `POST /api/auth/login` | `email`, `password` | Access token, refresh token, expiration |
| `POST /api/auth/refresh` | `refresh_token` | Updated credentials; replace the old pair |
| `GET /api/auth/me` | Bearer | Verified user identity |
| `POST /api/auth/logout` | Bearer | 204; clears the current session on the provider |

Discard the tokens on logout. An already-issued access token can remain valid
until it expires. Never log tokens or put database credentials in the frontend.
Hosted Supabase email confirmation stays enabled. Before a demo, confirm a test
account in the test project, or set up a proper sender for outside addresses.

## Retrieve saved chats

`GET /api/chats` lists the signed-in user’s chats, latest first.
`GET /api/chats/{chat_id}` returns `messages` in display order and the current
`pending` prompt (or null). A different user receives 404. The saved graph can
resume a pending clarification after the API process restarts. Repeating an
identical saved follow-up returns the saved reply; a different reply for the
same interrupt returns 409. This is not a guarantee that an interruption between
a graph write and a transcript write will be recovered automatically.

## Start a conversation

Send `POST /api/chats` with `Content-Type: application/json`:

```json
{"message":"I need an EC2 instance for a class project."}
```

A successful request returns HTTP 201. One possible response is:

```json
{
  "chat_id": "8791d364-b42e-432f-8ae1-d34e82b57f25",
  "type": "missing_detail",
  "interrupt_id": "example-question-id",
  "field": "operating_system",
  "question": "Which operating system should the VM use: Ubuntu or Windows?"
}
```

## Continue the conversation

Send `POST /api/chats/{chat_id}/messages` with `Content-Type: application/json`. Replace `{chat_id}` with the ID from the response and send the latest `interrupt_id` verbatim. The IDs below illustrate the format. A successful follow-up returns HTTP 200.

**Answer a clarification**

```json
{"action":"clarify","interrupt_id":"example-question-id","message":"Ubuntu, small, in us-east-2."}
```

The agent may ask another question or return a plan for review. An abbreviated plan response looks like this:

```json
{
  "chat_id": "8791d364-b42e-432f-8ae1-d34e82b57f25",
  "type": "approval",
  "interrupt_id": "example-plan-id",
  "question": "Do you approve this VM plan?",
  "plan": {"operating_system":"ubuntu","compute_size":"small (t3.micro)","region":"us-east-2","disk_gb":30}
}
```

**Request a revision**

```json
{"action":"change","interrupt_id":"example-plan-id","changes":"Increase the disk to 40 GB."}
```

**Approve the revised plan**

```json
{"action":"approve","interrupt_id":"example-revised-plan-id"}
```

Approval submits the approved plan for launch in the same request when a provisioning service is configured. If submission returns HTTP 503, retry the same approval with the same `chat_id` and `interrupt_id`. Once a configured provider accepts it, the same request returns the existing resource ID. With no provider configured, an approved plan is stored without launching an instance. The final response includes `"type":"approved"`, the `chat_id`, the approved `plan`, and these launch fields:

| Launch status | Resource ID | What to display |
| --- | --- | --- |
| `accepted` | UniCompute resource UUID | Show **Launching** and poll the instance endpoint for its state. |
| `not_configured` | `null` | Show that the plan was approved and launch is unavailable in this environment. |

## Chat response types

| Response type | What to display |
| --- | --- |
| `missing_detail` | Show `question` and a reply field. |
| `approval` | Show `plan` and controls to approve it or request changes. |
| `approved` | Show the approved `plan` and the result indicated by `launch_status`. |
| `message` | Show the agent's text from `message`. |

Keep the latest reply for each chat so the controls send its current `interrupt_id`. A 409 means the reply is stale, the chat is complete, or the action does not match what the agent is waiting for. A 404 means the chat was not found. A 422 means the request failed validation. A 503 means the agent is missing its Gemini configuration.

The authenticated backend stores transcripts and graph checkpoints in PostgreSQL. The explicit loopback demo uses memory instead.

## Connect a browser frontend

If the frontend calls FastAPI directly from a different origin, set `UNICOMPUTE_ALLOWED_ORIGINS` in the backend shell before starting Uvicorn:

```sh
export UNICOMPUTE_ALLOWED_ORIGINS=http://localhost:3000
python -m uvicorn api:app --reload
```

Use the frontend's exact scheme, hostname, and port, with no path or trailing slash. For multiple frontend URLs, separate the origins with commas. Restart Uvicorn after changing the setting. Leave it unset for a same-origin frontend or a frontend development proxy.

## Instance endpoints

`GET /api/instances` returns HTTP 200 with a list of instance summaries, or an empty list when the caller has no instances. Example:

```json
[
  {
    "id": "483039ee-356f-4e40-a432-dda7dc92848f",
    "name": "Class VM",
    "region": "us-east-2",
    "status": "running"
  }
]
```

Use the returned UniCompute resource ID in `POST /api/instances/{instance_id}/actions`. Send a JSON body such as `{"action":"stop"}`. Supported actions are `start`, `stop`, `reboot`, and `terminate`. HTTP 202 with an empty body means the service accepted the action. Refresh the instance list to see its current state. HTTP 404 means the instance is unavailable to the caller.

The routes return HTTP 503 when no provider is configured. Use
`UNICOMPUTE_CLOUD_MODE=simulated` for a safe end-to-end test: records and lifecycle
states are persisted in Postgres and explicitly labeled simulated; there are no
AWS calls. Unsupported state transitions return 409. Every query and action is
scoped to the authenticated owner.

## Wire up provisioning

Provisioning requires the authenticated database owner. By default the API can
approve a plan without launching anything. In simulator mode it returns a saved
resource with `simulated: true`. Live AWS remains opt-in and requires
`UNICOMPUTE_CLOUD_MODE=aws`, an exact `UNICOMPUTE_AWS_ACCOUNT_ID`, an approved
`UNICOMPUTE_AWS_NETWORKS` JSON map of region to `subnet_id` and
`security_group_id`, and an AWS role with the scoped permissions. Reviewed
networks must be private. Do not enable live mode before validating IAM,
launch networking, service quotas and billing in the intended AWS account.

- `save_pending_launch()` atomically stores the exact `VMPlan` and its display summary before FastAPI resumes the graph. Key the record by chat ID and approval interrupt ID, and return the existing record if it is already saved.
- `get_launch()` loads the record and its resource ID, if accepted, so a retry can recover even after the graph checkpoint is gone.
- `submit_launch()` uses the saved plan and stable `request_id`. Deduplicate submissions in storage and at AWS, including concurrent calls or a lost response. Persist the resource ID before returning it and record the AWS ID and status for instance reads. Raise `LaunchUnavailable` for a retryable submission failure.

The signed-in flow is tested against disposable PostgreSQL with a deterministic model. Provider contract tests use doubles. The AWS adapter is covered by stubbed EC2 contract tests and is not verified against a live account. The simulator exercises the same HTTP routes without creating cloud infrastructure.
