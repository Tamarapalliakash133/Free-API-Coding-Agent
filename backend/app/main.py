"""FastAPI entry point: jobs, workspace chat, handoff and safe preview."""
import asyncio
import io
import os
import shutil
import time
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent import Agent, list_files, safe_path
from .config import allowed_hosts, configure_environment, frontend_origins, refresh_environment
from .router import Router, load_models
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
configure_environment(ROOT)
DATA = Path(os.getenv("DATA_DIR", ROOT / "data"))
store = Store(DATA / "devrelay.db")
router = Router(load_models(Path(os.getenv("PROVIDERS_FILE", ROOT / "providers.yaml"))), store)
DEFAULT_SANDBOX = "none" if os.getenv("RENDER") else "docker"
agent = Agent(store, router, DATA / "workspaces", os.getenv("SANDBOX", DEFAULT_SANDBOX).split("#")[0].strip())
WORKER_COUNT = max(1, min(int(os.getenv("WORKER_COUNT", "3")), 8))


async def worker(worker_id: int) -> None:
    for p in store.list_projects():
        if p["status"] == "running":
            store.update_project(p["id"], status="queued")
    while True:
        project = store.claim_next()
        if project:
            if refresh_environment(ROOT):
                agent.sandbox = os.getenv("SANDBOX", DEFAULT_SANDBOX).split("#")[0].strip()
            store.add_event(project["id"], "worker", f"worker {worker_id} claimed the job")
            await agent.run(project["id"], project)
        else:
            await asyncio.sleep(1)


@asynccontextmanager
async def lifespan(_: FastAPI):
    store.recover_interrupted()
    tasks = [asyncio.create_task(worker(i + 1)) for i in range(WORKER_COUNT)]
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Akash", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=frontend_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts())


@app.get("/healthz", include_in_schema=False)
def health() -> dict[str, bool]:
    return {"ok": True}


class NewProject(BaseModel):
    description: str = Field(min_length=10, max_length=8000)


class EditRequest(BaseModel):
    message: str = Field(min_length=3, max_length=8000)


def require(pid: int) -> dict:
    project = store.get_project(pid)
    if not project:
        raise HTTPException(404, "project not found")
    return project


def summary(project: dict) -> dict:
    return {key: project[key] for key in ("id", "description", "status", "stage", "resume_at", "created")}


def handoff(pid: int, project: dict) -> dict:
    files = set(list_files(agent.workspace(pid)))
    stack = []
    if "backend/requirements.txt" in files:
        stack.append("Python / FastAPI backend")
    if "frontend/package.json" in files:
        stack.append("React / Vite frontend")
    if any("test" in part for path in files for part in path.split("/")):
        stack.append("automated tests")
    run = []
    if "backend/requirements.txt" in files:
        run += ["cd backend", "python -m venv .venv", ".venv\\Scripts\\activate", "pip install -r requirements.txt", "uvicorn app.main:app --reload"]
    if "frontend/package.json" in files:
        stack.append("React / Vite frontend"); run += ["cd frontend", "npm install", "npm run dev"]
    elif "frontend/index.html" in files:
        stack.append("Static HTML / CSS / JS"); run += ["python -m http.server 3000 -d frontend"]
    elif "index.html" in files:
        stack.append("Static HTML / CSS / JS"); run += ["python -m http.server 3000"]
    if any("test" in part for path in files for part in path.split("/")): stack.append("automated tests")
    return {"about": project["description"], "stack": stack, "run": run, "zip": f"/api/projects/{pid}/download"}

def _preview_entry(workspace: Path) -> tuple[Path, Path, bool] | None:
    dist_dir = workspace / "frontend" / "dist"
    if (dist_dir / "index.html").is_file():
        return dist_dir / "index.html", dist_dir / "assets", True
    if not (workspace / "frontend" / "package.json").is_file() and (workspace / "frontend" / "index.html").is_file():
        return workspace / "frontend" / "index.html", workspace / "frontend", False
    if not (workspace / "package.json").is_file() and (workspace / "index.html").is_file():
        return workspace / "index.html", workspace, False
    return None


@app.get("/api/models")
def models():
    refresh_environment(ROOT)
    return router.status()


@app.get("/api/projects")
def projects():
    return [summary(project) for project in store.list_projects()]


@app.post("/api/projects", status_code=201)
def create(body: NewProject):
    pid = store.create_project(body.description)
    agent.memory.remember(pid, "user", body.description, "brief")
    return summary(require(pid))


@app.get("/api/projects/{pid}")
def detail(pid: int):
    project = require(pid)
    plan = project["state"].get("plan", {})
    return {**summary(project), "plan": plan.get("summary", ""), "total_files": len(plan.get("files", [])),
            "done_files": len(project["state"].get("done", [])), "files": list_files(agent.workspace(pid)),
            "events": store.events(pid), "history": store.messages(pid),
            "memory": {"enabled": agent.memory.enabled, "status": agent.memory.reason},
            "preview_available": _preview_entry(agent.workspace(pid)) is not None, "handoff": handoff(pid, project)}


@app.post("/api/projects/{pid}/resume")
def resume(pid: int):
    project = require(pid)
    if project["status"] not in ("failed", "paused", "needs_attention", "completed_unverified"):
        raise HTTPException(409, f"cannot resume a {project['status']} project")
    state = {**project["state"], "debug_rounds": 0}
    stage = "test" if project["status"] == "completed_unverified" else project["stage"]
    store.update_project(pid, status="queued", stage=stage, state=state, resume_at=None)
    return {"ok": True}


@app.post("/api/projects/{pid}/messages", status_code=202)
def edit_project(pid: int, body: EditRequest):
    project = require(pid)
    if project["status"] in ("running", "queued"):
        raise HTTPException(409, "wait for the current run to finish before requesting an edit")
    if not list_files(agent.workspace(pid)):
        raise HTTPException(409, "there are no generated files to edit yet")
    state = {**project["state"], "edit_request": body.message, "debug_rounds": 0}
    store.add_event(pid, "user", f"edit request: {body.message}")
    agent.memory.remember(pid, "user", body.message, "edit")
    store.update_project(pid, status="queued", stage="edit", state=state, resume_at=None)
    return {"ok": True, "message": "edit queued"}


@app.delete("/api/projects/{pid}")
def delete_project(pid: int):
    project = require(pid)
    if project["status"] == "running":
        raise HTTPException(409, "cannot delete a running project; wait for it to finish")
    ws = agent.workspaces / str(pid)
    if ws.exists():
        shutil.rmtree(ws, ignore_errors=True)
    agent.memory.forget(pid)
    store.delete_project(pid)
    return {"ok": True}


@app.get("/api/projects/{pid}/file", response_class=PlainTextResponse)
def read_file(pid: int, path: str):
    require(pid)
    if path not in list_files(agent.workspace(pid)):
        raise HTTPException(404, "file not found")
    return safe_path(agent.workspace(pid), path).read_text(encoding="utf-8", errors="replace")


@app.get("/api/projects/{pid}/preview", response_class=HTMLResponse)
def preview(pid: int):
    require(pid)
    entry = _preview_entry(agent.workspace(pid))
    if not entry:
        raise HTTPException(409, "preview is available after the generated frontend build passes")
    index, _, is_dist = entry
    prefix = f"/api/projects/{pid}/preview/assets/"
    html = index.read_text(encoding="utf-8", errors="replace")
    if is_dist:
        return html.replace('"/assets/', f'"{prefix}').replace("'/assets/", f"'{prefix}")
    if "<base " not in html.lower():
        base_tag = f'<base href="{prefix}">'
        if "<head>" in html:
            html = html.replace("<head>", f"<head>\n  {base_tag}", 1)
        elif "<head " in html:
            html = html.replace(">", f">\n  {base_tag}", 1)
        else:
            html = f"{base_tag}\n{html}"
    return html


@app.get("/api/projects/{pid}/preview/assets/{path:path}")
def preview_asset(pid: int, path: str):
    require(pid)
    entry = _preview_entry(agent.workspace(pid))
    if not entry: raise HTTPException(404, "asset not found")
    _, asset_root, _ = entry
    try: asset = safe_path(asset_root, path)
    except ValueError: raise HTTPException(404, "asset not found")
    if not asset.is_file(): raise HTTPException(404, "asset not found")
    return FileResponse(asset)


@app.get("/api/projects/{pid}/download")
def download(pid: int):
    require(pid)
    workspace = agent.workspace(pid)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in list_files(workspace):
            archive.write(workspace / path, path)
    return Response(buffer.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="project-{pid}.zip"'})


UI = ROOT.parent / "frontend" / "dist"
if UI.is_dir():
    app.mount("/", StaticFiles(directory=UI, html=True), name="ui")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8000")), reload=False)
