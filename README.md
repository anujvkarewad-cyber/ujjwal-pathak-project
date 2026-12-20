# Ujjwal Pathak — Mentor Platform

FastAPI mentor backend + React mentor dashboard + ICAI content pipeline.

## Quick start (GitHub Codespaces / local)

```bash
./run-backend.sh     # API  → http://localhost:8010  (imports 94 chapters, DEV_AUTH_BYPASS=1)
./run-frontend.sh    # UI   → http://localhost:3000/ai-content/queue
```

Full setup, URLs, mentor access and import details: **[CODESPACES.md](CODESPACES.md)**.

## Layout

| Path | What |
|------|------|
| `backend/` | FastAPI app (content review, analytics, student sync, auth) |
| `backend/import_original.py` | Imports `content-pipeline/generated/**/*.json` into the backend content DB and deletes all SEED_DEMO records |
| `frontend/` | React (CRA + craco) mentor dashboard |
| `content-pipeline/` | Chapter catalog + generation/validation/publish stages |
| `backend/account_reset.py` | Idempotent emergency reset of four student logins (UMP0043/0081/0088/0090) back to their Sheet password, with forced password change |
| `Dockerfile` | Koyeb image: builds the SPA, serves it + the API from one container |
| `.devcontainer/` | Codespaces setup (auto-installs backend + frontend deps) |

## Deployment

The mentor dashboard and backend deploy to **Google Cloud Run** through the
`deploy-cloud-run` GitHub Actions workflow on pushes to `main`. See
**[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** for the current deployment policy
and the separate student-app OTA release path.

## Tests

```bash
cd backend && ../.venv/bin/python -m pytest -q
```
