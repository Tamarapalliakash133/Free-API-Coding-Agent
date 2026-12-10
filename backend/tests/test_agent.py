import asyncio
import json

import httpx
import pytest

from app.agent import Agent, safe_path
from app.router import Model, Router
from app.store import Store

PLAN = {"summary": "adder", "contract": "add(a, b)", "files": [
    {"path": "backend/calc.py", "role": "backend", "purpose": "add"},
    {"path": "backend/tests/test_calc.py", "role": "tester", "purpose": "test add"},
]}
TEST_FILE = "from calc import add\n\ndef test_add():\n    assert add(2, 3) == 5\n"


def model(name):
    return Model(name, f"http://{name}/v1", name, "FAKE_KEY", 1000, 10**6, 1000, 4000, [])


def reply(text, finish="stop"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": finish}]})


def make(tmp_path, handler, names, **kw):
    store = Store(tmp_path / "db.sqlite")
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return store, Router([model(n) for n in names], store, client, **kw)


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv("FAKE_KEY", "x")


def test_failover_and_continuation_across_models(tmp_path):
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body["model"])
        if body["model"] == "a":
            return httpx.Response(429, headers={"retry-after": "500"})
        if body["model"] == "b":
            if len(seen) == 2:
                return reply("hello ", "length")
            return httpx.Response(500)
        assert body["messages"][-2] == {"role": "assistant", "content": "hello "}
        return reply("world")

    _, router = make(tmp_path, handler, ["a", "b", "c"])
    out = asyncio.run(router.complete("backend", [{"role": "user", "content": "hi"}], lambda *_: None))
    assert out == "hello world" and seen == ["a", "b", "b", "c"]


def test_workers_claim_each_project_once(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    ids = [store.create_project(f"project {n} is long enough") for n in range(3)]
    claims = [store.claim_next(), store.claim_next(), store.claim_next(), store.claim_next()]
    assert [p["id"] for p in claims[:3]] == ids
    assert claims[-1] is None
    assert all(store.get_project(pid)["status"] == "running" for pid in ids)


def test_pipeline_pauses_resumes_and_debugs(tmp_path):
    calls = {"plan": 0, "calc": 0}
    quota_out = {"on": False}

    def handler(request):
        prompt = json.loads(request.content)["messages"][1]["content"]
        if quota_out["on"]:
            return httpx.Response(429, headers={"retry-after": "3600"})
        if prompt.startswith("Design"):
            calls["plan"] += 1
            return reply(json.dumps(PLAN))
        if "Write the file `backend/calc.py`" in prompt:
            calls["calc"] += 1
            quota_out["on"] = True  # quota runs out right after the first file
            return reply("```python\ndef add(a, b):\n    return a - b\n```")
        if "Write the file" in prompt:
            return reply(TEST_FILE)
        if "build or tests failed" in prompt:
            return reply("=== FILE: backend/calc.py ===\ndef add(a, b):\n    return a + b\n=== END ===\n"
                         "=== FILE: backend/tests/test_calc.py ===\ndef test_add():\n    pass\n=== END ===")
        return reply("NO CHANGES")

    store, router = make(tmp_path, handler, ["a"])
    agent = Agent(store, router, tmp_path / "ws", "local")
    pid = store.create_project("make an adder please")
    asyncio.run(agent.run(pid))
    p = store.get_project(pid)
    assert p["status"] == "paused" and p["state"]["done"] == ["backend/calc.py"]

    # New objects, same database: simulates a restart after the quota resets.
    quota_out["on"] = False
    store2, router2 = make(tmp_path, handler, ["a"])
    asyncio.run(Agent(store2, router2, tmp_path / "ws", "local").run(pid))
    assert store2.get_project(pid)["status"] == "completed", store2.events(pid)
    assert calls == {"plan": 1, "calc": 1}  # finished work was not redone
    assert (tmp_path / "ws" / str(pid) / "backend/tests/test_calc.py").read_text() == TEST_FILE


@pytest.mark.parametrize("bad", ["../x", "/etc/passwd", "a/../../x", "C:\\x", ".git/config", ""])
def test_unsafe_paths_rejected(tmp_path, bad):
    with pytest.raises(ValueError):
        safe_path(tmp_path, bad)
