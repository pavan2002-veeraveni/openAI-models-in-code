# Model Lab — Topic 13 Assessment Console

A local full-stack app for practicing the five Topic 13 OpenAI model tasks. The frontend is React + TypeScript, the API is FastAPI, and SQLite plus JSONL persist call evidence. Mock mode is on by default in the UI; live calls require a backend-only `OPENAI_API_KEY`.

## Quick start

### Backend (Python 3.10+)

```powershell
cd backend
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

### Frontend (Node.js 18+)

In a second terminal:

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. The API is available at http://localhost:8000 and its OpenAPI UI at http://localhost:8000/docs.

To enable live calls, set `OPENAI_API_KEY` in the backend process environment, then select **Live API** in the UI. Example for PowerShell:

```powershell
$env:OPENAI_API_KEY = 'your-key-here'
python -m uvicorn app.main:app --reload --port 8000
```

The key is read only by the backend. Do not paste it into frontend configuration or commit it. `OPENAI_MINI_MODEL`, `OPENAI_FRONTIER_MODEL`, and `OPENAI_TIMEOUT_SECONDS` can be set in the backend environment. DB and ledger paths are configurable with `ASSESSMENT_DB` and `ASSESSMENT_LEDGER`.

## Assessment features

- **Client wrapper:** explicit 20-second default timeout, up to three attempts, capped exponential backoff for transient failures, input/output limits, a 4,000-token estimated combined budget, typed request validation, and output validation.
- **Parameters:** fixed ten-prompt experiment. Save runs by repeating with different parameter settings; each result includes prompt ID, selected model, settings, tokens, latency, and status.
- **Streaming:** SSE chunks display incrementally; the browser cancel button aborts the request.
- **Usage ledger:** SQLite call records and append-only `backend/data/usage.jsonl` entries. Unknown pricing remains `null`/“unknown”; no price is assumed.
- **Model policy:** short tasks route to `OPENAI_MINI_MODEL`; longer prompts or prompts containing explicit complexity markers route to `OPENAI_FRONTIER_MODEL`. A user can override the route for comparison.
- **Mock mode:** demonstrates flows without network access, credentials, or paid API requests. Mock results are labeled as mock and must not be reported as live measurements.

## Workflow architecture

```mermaid
flowchart LR
  U[User] --> FE[React + TypeScript UI]
  FE -->|JSON / SSE| API[FastAPI routes]
  API --> GUARD[Schema, size and token-budget checks]
  GUARD --> POLICY[Task/model policy]
  POLICY --> CLIENT[OpenAI adapter: timeout + bounded retry]
  CLIENT --> OAI[OpenAI API]
  OAI --> VALID[Output validation]
  VALID --> DB[(SQLite calls ledger)]
  VALID --> JSONL[Append-only usage.jsonl]
  DB --> FE
```

Pipeline: user action → frontend checks → API schema and budget validation → model selection → bounded provider request → output validation → persistence and ledger append → UI result and evidence. Streaming sends SSE chunks until done or cancelled.

## Verification

```powershell
cd backend
python -m pytest -q
```

```powershell
cd frontend
npm run build
```

The tests use mocks and do not call OpenAI. They cover retry and terminal failure, budget rejection, model policy, JSONL/SQLite persistence, the ten-prompt set, API mock completion, missing-key behavior, and mock streaming.

## Documentation

Full documentation (codebase structure, system design & diagrams, implementation details, execution guide, testing & results, and Docker/CI/CD pipeline) is available in [docs/README.md](docs/README.md).

## Evidence and known limits

Calls appear in the Usage ledger and `backend/data/usage.jsonl`. Cost is deliberately unknown until verified prices are configured in `backend/app/core.py`. Streaming token usage is currently marked unknown because the stream implementation does not request provider usage chunks. Failed and cancelled calls are persisted with unknown token/cost fields and a safe error category. Cancellation stops the client stream; upstream cancellation depends on provider transport behavior. The model policy is a transparent educational heuristic and should be evaluated against the actual task set before making quality claims.
