import asyncio

import pytest

from app.router import Model, NoModelAvailable, Router
from app.store import Store


def make_model(key_env: str, *, tpm: int = 1000, context_window: int = 32768) -> Model:
    return Model("test", "https://example.test/v1", "test-model", key_env, 10, tpm, 100, 1000, [], context_window)


def test_missing_key_reports_key_configuration_not_prompt_size(tmp_path, monkeypatch):
    monkeypatch.delenv("MISSING_PROVIDER_KEY", raising=False)
    router = Router([make_model("MISSING_PROVIDER_KEY")], Store(tmp_path / "db.sqlite"))

    with pytest.raises(NoModelAvailable, match="no provider API keys configured"):
        asyncio.run(router.complete("planner", [{"role": "user", "content": "small form"}], lambda *_: None))


def test_small_tpm_is_reported_as_a_quota_problem_not_a_context_problem(tmp_path, monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "configured")
    router = Router([make_model("TEST_PROVIDER_KEY", tpm=1000, context_window=32768)], Store(tmp_path / "db.sqlite"))

    # The model has ample context, but insufficient throughput for this request
    # plus a useful reply. It must not be called a prompt-size failure.
    prompt = [{"role": "user", "content": "x" * 5000}]
    with pytest.raises(NoModelAvailable, match="per-minute token quota"):
        asyncio.run(router.complete("planner", prompt, lambda *_: None))
