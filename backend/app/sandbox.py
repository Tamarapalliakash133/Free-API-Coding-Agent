"""Builds and tests generated projects, preferably inside Docker."""
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TestResult:
    ran: bool
    passed: bool
    output: str


def _run(cmd: list[str], cwd: Path, env: dict | None = None, timeout: int = 600) -> tuple[bool, str]:
    try:
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                           errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout}s: {' '.join(cmd)}"
    except OSError as exc:
        return False, str(exc)
    return p.returncode == 0, (p.stdout + p.stderr)[-6000:]


def _steps(ws: Path) -> list[tuple[str, str]]:
    steps = []
    py = "backend" if (ws / "backend").is_dir() else "."
    if any((ws / py).rglob("test_*.py")):
        steps.append(("python", py))
    for node in ("frontend", "."):
        if (ws / node / "package.json").is_file():
            steps.append(("node", node))
            break
    return steps


def _docker(ws: Path, image: str, workdir: str, script: str, network: bool) -> tuple[bool, str]:
    cmd = ["docker", "run", "--rm", "--memory", "1g", "--cpus", "2", "--pids-limit", "256",
           "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
           "-v", f"{ws.resolve()}:/work", "-w", f"/work/{workdir}"]
    if not network:
        cmd += ["--network", "none"]
    return _run(cmd + [image, "sh", "-c", script], ws)


def _python_docker(ws: Path, d: str) -> tuple[bool, str]:
    ok, out = _docker(ws, "python:3.12-slim", d,
                      "pip install -q --target /work/.deps pytest "
                      "$(test -f requirements.txt && echo -r requirements.txt)", network=True)
    if not ok:
        return ok, "dependency install failed:\n" + out
    return _docker(ws, "python:3.12-slim", d, "PYTHONPATH=/work/.deps:. python -m pytest -q", network=False)


def _node_docker(ws: Path, d: str) -> tuple[bool, str]:
    ok, out = _docker(ws, "node:22-slim", d, "npm install --ignore-scripts --no-audit --no-fund", network=True)
    if not ok:
        return ok, "npm install failed:\n" + out
    return _docker(ws, "node:22-slim", d, "npm run build", network=False)


def _clean_env() -> dict:
    """Environment without API keys or other secrets."""
    keep = ("PATH", "HOME", "SYSTEMROOT", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA", "USERPROFILE",
            "HTTP_PROXY", "HTTPS_PROXY", "SSL_CERT_FILE", "PIP_INDEX_URL")
    return {k: v for k, v in os.environ.items() if k.upper() in keep}


def _python_local(ws: Path, d: str) -> tuple[bool, str]:
    venv = ws / ".venv"
    python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    env = _clean_env()
    if not python.exists():
        ok, out = _run([sys.executable, "-m", "venv", str(venv)], ws, env)
        if not ok:
            return ok, out
    install = [str(python.absolute()), "-m", "pip", "install", "-q", "pytest"]
    if (ws / d / "requirements.txt").is_file():
        install += ["-r", "requirements.txt"]
    ok, out = _run(install, ws / d, env)
    if not ok:
        return ok, "dependency install failed:\n" + out
    return _run([str(python.absolute()), "-m", "pytest", "-q"], ws / d, {**env, "PYTHONPATH": "."})


def _node_local(ws: Path, d: str) -> tuple[bool, str]:
    npm = shutil.which("npm")
    if not npm:
        return False, "npm is not installed"
    ok, out = _run([npm, "install", "--ignore-scripts", "--no-audit", "--no-fund"], ws / d, _clean_env())
    if not ok:
        return ok, "npm install failed:\n" + out
    return _run([npm, "run", "build"], ws / d, _clean_env())


def run_tests(ws: Path, mode: str) -> TestResult:
    if mode not in ("docker", "local", "auto"):
        return TestResult(False, False, "testing is disabled (SANDBOX=none)")
    docker_ok = bool(shutil.which("docker")) and _run(["docker", "info"], ws, timeout=30)[0]
    if mode == "docker" and not docker_ok:
        return TestResult(False, False, "Docker is not running, so the code was not tested. Start Docker Desktop or set SANDBOX=local in backend/.env.")
    effective_mode = "docker" if (mode == "docker" or (mode == "auto" and docker_ok)) else "local"
    steps = _steps(ws)
    if not steps:
        if any(ws.rglob("*.html")):
            return TestResult(True, True, "--- static html: PASS ---\nStatic HTML/CSS/JS files present (no build or pytest step required).")
        return TestResult(True, False, "no tests or build found: add pytest tests under backend/tests")
    runners = {("python", "docker"): _python_docker, ("node", "docker"): _node_docker,
               ("python", "local"): _python_local, ("node", "local"): _node_local}
    report, passed = [], True
    for kind, directory in steps:
        ok, out = runners[kind, effective_mode](ws, directory)
        passed &= ok
        report.append(f"--- {kind} ({directory}): {'PASS' if ok else 'FAIL'} ---\n{out}")
    return TestResult(True, passed, "\n".join(report))
