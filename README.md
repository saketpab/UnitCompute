# UniCompute

## 1. First-Time Setup

Complete these steps once when setting up the project for the first time.

### Requirements
- Python 3.11+
- Node.js and npm
- A Supabase project with PostgreSQL and Auth enabled
- A Google AI Studio API key

### Step 1: Configure the backend

Open a terminal in the main project folder and navigate to `backend`. Then, create your environment file:

```powershell
cd backend
Copy-Item .env.example .env
```

Open `backend/.env` and fill in the required values:

- `DATABASE_URL`
- `SUPABASE_URL`
- `SUPABASE_PUBLISHABLE_KEY`
- `GOOGLE_API_KEY`

For local testing, set:

```env
UNICOMPUTE_CLOUD_MODE=simulated
```

This mode allows for testing VM functionality without creating actual AWS resources or needing to set up AWS stuff.

### Step 2: Install backend dependencies

From the `backend` directory:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

### Step 3: Initialize the database

Still inside `backend`, run:

```powershell
python -m database
python -m agent.checkpointing
```

These commands initialize the application database and LangGraph checkpoint tables. You only need to run them during initial setup or when introducing new database migrations.

### Step 4: Install frontend dependencies

Open a second terminal and navigate to `frontend`:

```powershell
cd frontend
npm install
```


## 2. Running the Project After First-Time Setup

Whenever you want to launch UniCompute, you only need to start the backend and frontend.

### Step 1: Start the backend

Open terminal:

```powershell
cd backend
uvicorn api:app --reload --host 127.0.0.1 --port 8000
```

### Step 2: Start the frontend

Open a second terminal:

```powershell
cd frontend
npm run dev
```

### Step 3: Open UniCompute

Open the local URL printed by Vite, normally http://127.0.0.1:5173

The backend API is available at http://127.0.0.1:8000

API documentation is available at http://127.0.0.1:8000/docs