# 04 — Execution Guide (Local, Docker & Live Mode)

## Prerequisites
- **Local development:** Python `3.10+` (`3.13` verified), Node.js `18+` (`22`/`24` verified)
- **Container execution:** Docker Engine / Docker Desktop (`29.x` verified)
- **Live OpenAI calls (optional):** `OPENAI_API_KEY` set in the backend environment only

---

## Option A — Run with Docker (Single Container, Recommended)

Serves both the compiled React UI and FastAPI API on one origin with persistent SQLite + JSONL storage.

> **Port note:** Port `8000` on this machine is already used by `topic3-reasoning-assessment-backend-1`, so we map host port **`8013`** (matching Topic 13) to container port `8000`.

### 1. Build the Image
```powershell
cd OpenAI-Models-Assessment-App
docker build -t openai-models-assessment-app:local -f Dockerfile .
```

### 2. Run in Mock / Offline Mode (Default)
```powershell
docker run -d --name model-lab --restart unless-stopped -p 8013:8000 -v model-lab-data:/app/data openai-models-assessment-app:local
```

### 3. Open in Browser
- **UI Console:** http://localhost:8013
- **Swagger / OpenAPI Docs:** http://localhost:8013/docs
- **Health Check:** http://localhost:8013/api/health
- **Guardrail & Status Evidence:** http://localhost:8013/api/status/evidence

### 4. Run in Live OpenAI Mode
```powershell
docker rm -f model-lab
docker run -d --name model-lab --restart unless-stopped `
  -p 8013:8000 `
  -e OPENAI_API_KEY="your-key-here" `
  -e OPENAI_MINI_MODEL="gpt-4o-mini" `
  -e OPENAI_FRONTIER_MODEL="gpt-4o" `
  -v model-lab-data:/app/data `
  openai-models-assessment-app:local
```
Then switch **RUN MODE** in the UI from **Mock / offline** to **Live API**.

### 5. Optional Verified Pricing Catalog
Costs stay `null` / `unknown` until you supply verified USD rates per 1M tokens:
```powershell
-e OPENAI_PRICING_JSON='{"gpt-4o-mini":[0.15,0.60],"gpt-4o":[2.50,10.00]}'
```

### 6. Manage Container
```powershell
docker ps --filter name=model-lab
docker logs -f model-lab
docker exec model-lab ls -la /app/data
docker rm -f model-lab
```

---

## Option B — Run Locally (Two Terminals)

### Terminal 1 — Backend (FastAPI)
```powershell
cd OpenAI-Models-Assessment-App\backend
python -m venv .venv                           # already created
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000
```
*(If port `8000` is busy, use `--port 8013` and set `$env:VITE_API_URL="http://localhost:8013"` in the frontend terminal.)*

### Terminal 2 — Frontend (React + Vite)
```powershell
cd OpenAI-Models-Assessment-App\frontend
npm install                                    # already installed
npm run dev
```
Open http://localhost:5173.

---

## Run Tests & Generate Evidence Artifacts

```powershell
# Backend compile + full pytest suite (42 tests, offline/mocked)
cd OpenAI-Models-Assessment-App\backend
.\.venv\Scripts\python.exe -m compileall -q app tests scripts
.\.venv\Scripts\python.exe -m pytest -v

# Single-command Topic 13 verification & evidence generator (mock mode)
.\.venv\Scripts\python.exe -m scripts.verify_tasks --mode mock

# Single-command live verification (requires OPENAI_API_KEY)
$env:OPENAI_API_KEY = "your-key-here"
.\.venv\Scripts\python.exe -m scripts.verify_tasks --mode live

# Frontend strict TypeScript check + production Vite build
cd ..\frontend
npm run build
```

---

## Troubleshooting

| Symptom | Cause | Resolution |
| --- | --- | --- |
| `Bind for 0.0.0.0:8000 failed: port is already allocated` | Another container (`topic3-reasoning-assessment-backend-1`) owns port `8000` | Map to `-p 8013:8000` or stop the conflicting container |
| `503 OPENAI_API_KEY is not configured` | Live mode selected without `OPENAI_API_KEY` in backend env | Use **Mock / offline** mode or set `OPENAI_API_KEY` on backend/container |
| `422 Budget rejection` | Input chars `> 12000`, `max_tokens > 1200`, or est. input + output `> 4000` | Shorten prompt or lower `max_tokens` |
| `429 Rate limit exceeded` | Exceeded `RATE_LIMIT_PER_MIN` (default `120`/min) | Wait briefly or raise `RATE_LIMIT_PER_MIN` |
| `tsc -b` complains about `import.meta.env` or React types | Missing `node_modules` or `vite-env.d.ts` | Run `npm ci` in `frontend/` and keep `frontend/src/vite-env.d.ts` |
| Cost shows `unknown` | Pricing catalog is intentionally unconfigured | Supply verified prices via `OPENAI_PRICING_JSON` |
