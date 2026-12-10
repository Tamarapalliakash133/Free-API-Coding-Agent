# DevRelay: a multi-model coding agent that runs on free API tiers

Describe an app; DevRelay plans it, writes it file by file, tests it, debugs it and reviews it,
switching between models when one hits its quota or fails. Its live workspace is designed like a
coding-agent control room: runs, routing activity, checkpoints, quotas, file inspection and export
are visible while work is happening.

## Run it
Needs Python 3.11+, Node 20+, and Docker (to test generated code safely).

```bash
cd frontend && npm install && npm run build
cd ../backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```
For local UI development, run `npm run dev` in `frontend/`.
Tests: `python -m pytest -q` in `backend/` (they set SANDBOX=local and install `pytest` into a temp venv).

## How it works
| Part | File | Job |
|---|---|---|
| Router | `backend/app/router.py` | role preference, RPM/RPD/TPM tracking, cooldowns, failover, continuing cut-off replies |
| Agent | `backend/app/agent.py` | plan → generate → test → debug (max 5 rounds) → review |
| Memory | `backend/app/store.py` | SQLite: project state, event log, quota usage |
| Sandbox | `backend/app/sandbox.py` | pytest and `npm run build` in Docker |
| Models | `backend/providers.yaml` | add or change providers/models without touching code |
| UI | `frontend/src/` | submit projects, watch activity and quotas, browse and download code |

Checkpoints are per file: after a restart or quota pause, finished files are not regenerated.
If every quota is used up, the project is paused and resumes on its own while the server is running.
Three workers claim jobs atomically by default (`WORKER_COUNT=3`), so multiple projects can progress
without ever being run twice. The router still limits each provider account independently.

The browser refreshes the selected run every 5 seconds while you watch it; that produces normal
`GET /api/projects/...` access-log lines, not new worker jobs. The project list refreshes every 10
seconds and model status every 30 seconds. Start Uvicorn with `--no-access-log` if you prefer to
hide these request lines in the terminal.

## Model sources and practical limits

DevRelay deliberately has no OpenAI dependency. It supports Google Gemini, Groq, Cerebras,
OpenRouter's live free-model router. Configure any subset in `backend/.env`; a missing key simply
leaves that model offline in the UI. Ollama is not used or supported.

For deployment, add the provider keys to the host's environment/secret settings. Those values take
priority over files. For local use, the server checks `ENV_FILE` (when set), then `backend/.env`,
then the project-root `.env`; copy `backend/.env.example` to the location you choose. Restart the
server after changing any key.

For Render, use `uvicorn app.main:app --host 0.0.0.0 --port $PORT` as the start command and
`/healthz` as the health-check path. The service automatically accepts its
`RENDER_EXTERNAL_HOSTNAME`; if you add a custom domain, set `ALLOWED_HOSTS` to a comma-separated
list of the public domains you want to accept.

Render does not provide the local Docker sandbox used for generated-project tests. The service
therefore defaults to `SANDBOX=none` on Render and reports generated projects as unverified. Do
not set `SANDBOX=local` in a public deployment, because that would execute generated code inside
the web-service process.

When the frontend and backend are separate Render services, set `VITE_API_URL` in the frontend to
the backend origin, for example `https://your-backend.onrender.com` without `/api`. Set
`FRONTEND_ORIGINS` in the backend to the frontend origin, for example
`https://your-frontend.onrender.com`. Both values are applied during the next deploy.

The OpenRouter integration uses `openrouter/free`, which dynamically selects from its active free
catalog instead of maintaining a brittle list of 50 model IDs. This is the most reliable way to
make a large, changing free fleet available behind one key. Free capacity is useful for development
and fallbacks, but it does not provide production uptime guarantees; use paid capacity and a proper
deployment/authentication layer for a public production service.

LangChain/LangGraph is not used: the router needs direct control of rate-limit headers and
partial replies, and a short state machine covers the pipeline. LangGraph would be a reasonable
choice later if you add parallel or branching agents.

## Limits of this version
- Best for small apps (up to 30 files). Free quotas will not cover large ones in a day.
- "completed" means the model-written tests passed and the frontend built. It does not prove
  the app does everything you asked. Review the code.
- A reply lost to a network error is requested again; only length-truncated replies are continued.
- One project runs at a time and has no user accounts. Add authentication before exposing it broadly.
- It builds new projects; it does not yet edit an existing codebase.
- `SANDBOX=local` runs AI-written code on your machine. Use Docker when you can.
- Free tiers may use your prompts for training, so do not send confidential code.
