# UniCompute frontend

The public landing and account pages lead to the signed-in workspace. Start with
a plain-English request or a preset, answer questions, revise the proposed VM,
and approve the current plan. Conversations can be reopened with their saved
transcript and pending action. The Instances tab lists account-owned instances
and offers lifecycle controls only when the API serves instance management.

## Run locally

Start authenticated FastAPI first (see [API docs](../docs/api.md)), then:

```sh
npm ci
UNICOMPUTE_API_ORIGIN=http://127.0.0.1:8000 npm run dev -- --port 4173
```

Open http://localhost:4173. A different loopback port may be specified with the
same environment variable. Production hosting must serve or reverse-proxy
`/api/*` to FastAPI on the **same HTTPS origin** as the built frontend. The
static Sites bundle alone does not provide that proxy or an API. No database
credential, Supabase key or backend environment file belongs in the frontend.

Access and refresh tokens remain in browser memory and are rotated on expiration
or a rejected access token. Reloading the tab requires signing in again; the
same user can then reopen their persisted chat. Sign-out clears client state
even if the server is unreachable. Hosted signup can require the user to confirm
their email before signing in; use only a confirmed test account for recordings.

If launch is not configured, approval records a plan but does not launch a VM.
The frontend says so explicitly. If a provider accepts a request, the UI
displays its resource ID and points to Instances for status rather than claiming
the VM is running. For the browser proof, use a test account and a backend with
no live provider or an explicitly configured simulator; never show passwords,
tokens, or database credentials.

```sh
npm run build
npm test
```
