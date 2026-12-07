# Backend

The backend is the integrated FastAPI service. See the project-root `README.md` for complete setup, environment variables, database initialization, authentication, AWS configuration, and test instructions.

Quick start from this directory:

```bash
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # Windows: Copy-Item .env.example .env
# Edit .env, then initialize PostgreSQL when DATABASE_URL is configured
python -m database
python -m agent.checkpointing
uvicorn api:app --reload --host 127.0.0.1 --port 8000
```

Never commit `.env`, database credentials, Supabase secrets, or AWS credentials. AWS credentials belong only on the backend host.
