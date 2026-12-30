# 06 — Docker & CI/CD Pipeline

## Multi-Stage `Dockerfile`
Location: [Dockerfile](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/Dockerfile)

```mermaid
flowchart LR
  S1["Stage 1: frontend-builder<br/>node:22-alpine<br/>npm ci + npm run build"] --> S3["Stage 3: runtime<br/>python:3.13-slim<br/>non-root appuser (10001)"]
  S2["Stage 2: python-builder<br/>python:3.13-slim<br/>/opt/venv + pip install"] --> S3
  S3 --> OUT["Single container on :8000<br/>SPA + FastAPI + /app/data volume"]
```

### Design Highlights
- **Reproducible builds:** Uses `npm ci` against `frontend/package-lock.json` and isolated `/opt/venv` from `backend/requirements.txt`.
- **Same-origin serving:** Passes `ARG VITE_API_URL=""` during the frontend build so the SPA calls `/api/*` on the same origin served by FastAPI (no CORS overhead in production).
- **Minimal context:** [.dockerignore](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/.dockerignore) excludes `.env`, `.venv`, `node_modules`, `dist`, caches, and docs (`~85–93 kB` context).
- **Least privilege:** Runs as non-root `appuser` (`10001:10001`). Only `/app/data` is declared as a persistent `VOLUME`.
- **Zero baked secrets:** `OPENAI_API_KEY` is never copied or defaulted in the image; it is passed only at runtime via `-e OPENAI_API_KEY=...`.
- **Built-in healthcheck:** Uses Python's stdlib `urllib.request` to probe `http://127.0.0.1:8000/api/health` (no extra `curl` package required).
- **Final image size:** `300MB` (verified on Docker Engine `29.10.2`).

---

## Single GitHub Actions CI/CD Workflow
Location: [.github/workflows/ci-cd.yml](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/.github/workflows/ci-cd.yml)

### Triggers & Controls
- Triggers: `push` to `main`, `pull_request` to `main`, and manual `workflow_dispatch`.
- Concurrency: cancels stale PR runs; never cancels `main` publishes.
- Least-privilege default permissions: `contents: read` (elevates `packages: write` solely inside the Docker publish job).

### Pipeline DAG

```mermaid
flowchart LR
  SEC["secret-hygiene<br/>(no .env, sk- scan)"] --> IMG["docker-build-and-deploy<br/>Buildx + smoke test + GHCR push"]
  BE["backend-test<br/>Python 3.13 + compileall + pytest"] --> IMG
  FE["frontend-build<br/>Node 22 + npm ci + Vite build"] --> IMG
```

### Job Summary
1. **`secret-hygiene`** — Fails if any `.env` file (other than `.env.example`) is tracked in git, or if any tracked file matches `sk-[A-Za-z0-9_-]{20,}`.
2. **`backend-test`** — Sets up Python `3.13` with pip cache, installs `backend/requirements.txt`, runs `compileall`, and executes `pytest -v` using isolated temp DB/ledger paths in `$RUNNER_TEMP`.
3. **`frontend-build`** — Sets up Node `22` with npm cache, runs `npm ci`, builds with `VITE_API_URL=""`, and uploads `frontend/dist` (7-day retention).
4. **`docker-build-and-deploy`** — Lowercases `github.repository` for GHCR compatibility, builds the image via Buildx with GHA layer cache, boots the container in offline/mock mode, runs end-to-end smoke assertions (`/api/health`, `/`, `/api/complete` mock & missing-key `503`, `/api/experiment`, `/api/stream`, `/api/calls`, `/api/ledger/summary`, `/api/ledger/export`, `/api/policy/evaluate` checking both `mini` and `frontier` usage, `/api/status/evidence`), prints container logs on failure, and on `main` pushes publishes tagged images (`branch`, `sha-...`, `latest`) to `ghcr.io/<owner>/<repo>` with a deployment summary.

### Repository Setup Note
Ensure `OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/` is pushed as the GitHub repository root so `.github/workflows/ci-cd.yml` is discovered automatically by GitHub Actions.
