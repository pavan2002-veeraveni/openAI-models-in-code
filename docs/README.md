# Model Lab (Topic 13) — Documentation Index

Complete technical documentation for **Model Lab — OpenAI Models Assessment Console**, built for **Topic 13: Implement OpenAI Models in Code**.

> **Important Note on Evidence:** All automated tests and saved verification reports in this repo were executed in **mock / offline mode** because no `OPENAI_API_KEY` was configured in the local environment. Mock results verify code paths, guardrails, routing, persistence, and UI flows only — they must not be reported as live OpenAI model benchmarks.

## Contents

| Document | Purpose |
| --- | --- |
| [PROJECT-DOCUMENT.md](PROJECT-DOCUMENT.md) | **Single comprehensive assessor-ready project report** (overview, requirements audit, design, architecture, API, guardrails, testing, results, ~300-word reflection, and submission checklist) |
| [01-codebase-structure.md](01-codebase-structure.md) | Repository layout, tech stack, dependencies, and module-by-module file responsibilities |
| [02-system-design.md](02-system-design.md) | Architecture & workflow diagrams, API contracts, SQLite/JSONL schemas, and security design |
| [03-implementation.md](03-implementation.md) | Implementation details for Tasks 1–5, all 6 guardrails, frontend console, and configuration env vars |
| [04-execution-guide.md](04-execution-guide.md) | Run commands for local development, Docker container (`http://localhost:8013`), live API mode, and troubleshooting |
| [05-testing-and-results.md](05-testing-and-results.md) | Test strategy, full catalog of all 45 pytest tests, verified outputs, guardrail logs, and Topic 13 scorecard |
| [06-docker-and-cicd.md](06-docker-and-cicd.md) | Multi-stage Dockerfile architecture, `.dockerignore`, and single GitHub Actions CI/CD workflow |

## Existing Artifacts & Evidence

| File | Description |
| --- | --- |
| [verification.txt](verification.txt) | Concise summary of latest backend, frontend, evidence, and CI/CD checks |
| [evidence/task-verification-report.md](evidence/task-verification-report.md) | Generated report from `python -m scripts.verify_tasks --mode mock` |
| [evidence/guardrail-logs.jsonl](evidence/guardrail-logs.jsonl) | Structured JSON log excerpts proving retry, timeout, hop cap, budget rejection, and output quarantine |

## Quick Links (When Running via Docker on Port `8013`)

- **Web Console:** http://localhost:8013
- **Swagger / OpenAPI:** http://localhost:8013/docs
- **Health Check:** http://localhost:8013/api/health
- **Status & Guardrail Evidence:** http://localhost:8013/api/status/evidence
