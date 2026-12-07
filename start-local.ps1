$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Backend = Join-Path $Root 'backend'
$Frontend = Join-Path $Root 'frontend'

if (-not (Test-Path (Join-Path $Backend '.env'))) {
    Copy-Item (Join-Path $Backend '.env.example') (Join-Path $Backend '.env')
    Write-Host 'Created backend/.env. Add your GOOGLE_API_KEY and AWS settings before using AI or AWS actions.' -ForegroundColor Yellow
}

$BackendCommand = "Set-Location '$Backend'; if (-not (Test-Path '.venv')) { py -3 -m venv .venv }; .\.venv\Scripts\Activate.ps1; python -m pip install -r requirements.txt; uvicorn api:app --reload --host 127.0.0.1 --port 8000"
$FrontendCommand = "Set-Location '$Frontend'; npm install; npm run dev"
Start-Process powershell -ArgumentList @('-NoExit', '-ExecutionPolicy', 'Bypass', '-Command', $BackendCommand)
Start-Process powershell -ArgumentList @('-NoExit', '-ExecutionPolicy', 'Bypass', '-Command', $FrontendCommand)
Write-Host 'Started backend and frontend terminals. Open the Vite URL shown in the frontend terminal.' -ForegroundColor Green
