# 1. Configure the backend

Open a terminal in `backend` and create your local environment file:

```powershell
# Windows
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

Edit `backend/.env` and set
- `DATABASE_URL`: PostgreSQL connection string for the application database.
- `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY`: Supabase Auth project settings.
- `GOOGLE_API_KEY`: Google AI Studio key for Gemini planning.
- `UNICOMPUTE_ALLOWED_ORIGINS`: include the Vite origin, normally `http://localhost:5173,http://127.0.0.1:5173`.
- `UNICOMPUTE_CLOUD_MODE`: use `simulated` for safe end-to-end tests or `aws` for actual EC2 operations.

For local AWS development, configure a named AWS CLI profile on the backend machine (never in the browser):

```bash
aws configure --profile unicompute
```

For real AWS mode, also set `UNICOMPUTE_AWS_ACCOUNT_ID` and `UNICOMPUTE_AWS_NETWORKS`. The latter is a JSON object mapping each allowed region to an approved private subnet and security group, for example:

```json
{"us-east-2":{"subnet_id":"subnet-0123456789abcdef0","security_group_id":"sg-0123456789abcdef0"}}
```

Set `UNICOMPUTE_AWS_PROFILE=unicompute` when using that local profile. In hosted deployments, prefer a scoped IAM role instead. The backend verifies the AWS account identity against `UNICOMPUTE_AWS_ACCOUNT_ID`. Do not use root credentials or place AWS secrets in frontend files.

`UNICOMPUTE_CLOUD_MODE=simulated` persists test VMs in PostgreSQL without contacting AWS. Use this before enabling `aws`. If cloud mode is unset, the assistant can prepare a plan but cannot launch it.

# 2. Install and test before starting the app

From `backend`:

```bash
python -m venv .venv
# Windows PowerShell: .venv\\Scripts\\Activate.ps1
# macOS / Linux: source .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
```

Run the tests that do not require a database or cloud account:

```bash
pytest -q tests/test_auth.py tests/test_api.py
```

The PostgreSQL integration tests require a separate, disposable test database. Set `TEST_DATABASE_URL` to that database (not your production database), then run:

```bash
pytest -q tests/test_database.py tests/test_persistence.py tests/test_cloud_service.py tests/test_backend.py
```

The test suite does not provision AWS resources. `test_auth.py` uses a deterministic fake auth transport; API tests use in-memory graph/test doubles. The cloud-service, database, persistence, and backend integration tests require PostgreSQL and create/drop isolated test schemas in the database named by `TEST_DATABASE_URL`.

Build-check the frontend before starting the servers:

```bash
cd ../frontend
npm ci
npm run build
```

# 3. Initialize PostgreSQL and start the backend

After configuring `DATABASE_URL`, run the schema and LangGraph checkpoint setup from `backend`:

```bash
python -m database
python -m agent.checkpointing
```

Then start the API:

```bash
uvicorn api:app --reload --host 127.0.0.1 --port 8000
```

Vite proxies `/api` and `/health` to the backend on port 8000.
API documentation: http://127.0.0.1:8000/docs
Health check: http://127.0.0.1:8000/health

# 4. Start the frontend

In a second terminal:

```bash
cd frontend
npm ci
npm run dev
```
