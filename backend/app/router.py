"""Picks a model for each request, tracks free quotas and fails over."""
import asyncio
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx
import yaml

from .store import Store

CONTINUE_PROMPT = (
    "Your previous output was cut off. Continue from the exact character where it stopped. "
    "Do not repeat anything, do not add commentary or code fences."
)


@dataclass
class Model:
    id: str
    base_url: str
    model: str
    key_env: str
    rpm: int
    tpm: int
    rpd: int
    max_output: int
    roles: list[str] = field(default_factory=list)
    # Context capacity is independent from a provider's per-minute quota.
    # The default is deliberately conservative and can be overridden in YAML.
    context_window: int = 32768

    @property
    def key(self) -> str:
        return os.getenv(self.key_env, "").strip()


class QuotaExhausted(Exception):
    def __init__(self, resume_at: float, reason: str):
        super().__init__(reason)
        self.resume_at = resume_at


class NoModelAvailable(Exception):
    """Waiting will not help: nothing is configured or the request fits no model."""


def load_models(path: Path) -> list[Model]:
    return [Model(**m) for m in yaml.safe_load(path.read_text(encoding="utf-8"))["models"]]


def estimate_tokens(messages: list[dict]) -> int:
    return sum(len(m["content"]) for m in messages) // 3 + 50


def _retry_after(response: httpx.Response, default: float) -> float:
    try:
        return max(float(response.headers["retry-after"]), 1.0)
    except (KeyError, ValueError):
        return default


class Router:
    def __init__(self, models: list[Model], store: Store, client: httpx.AsyncClient | None = None,
                 max_wait: float = 90):
        self.models = models
        self.store = store
        self.client = client or httpx.AsyncClient(timeout=180)
        self.max_wait = max_wait
        self.cooldown: dict[str, tuple[float, str]] = {}

    def _wait_time(self, m: Model, needed: int) -> float:
        """Seconds until this model can take a request of `needed` tokens (0 = now)."""
        now = time.time()
        waits = [self.cooldown.get(m.id, (0, ""))[0] - now]
        day = self.store.usage_since(m.id, now - 86400)
        if len(day) >= m.rpd:
            waits.append(day[len(day) - m.rpd][0] + 86400 - now)
        minute = [u for u in day if u[0] > now - 60]
        if len(minute) >= m.rpm:
            waits.append(minute[len(minute) - m.rpm][0] + 60 - now)
        if minute and sum(t for _, t in minute) + needed > m.tpm:
            waits.append(minute[-1][0] + 60 - now)
        return max(0.0, *waits)

    def status(self) -> list[dict]:
        now = time.time()
        out = []
        for m in self.models:
            until, reason = self.cooldown.get(m.id, (0, ""))
            out.append({
                "id": m.id, "model": m.model, "configured": bool(m.key), "roles": m.roles,
                "used_today": len(self.store.usage_since(m.id, now - 86400)), "rpd": m.rpd,
                "cooldown_seconds": max(0, int(until - now)), "reason": reason if until > now else "",
            })
        return out

    def _candidates(self, role: str) -> list[Model]:
        configured = [m for m in self.models if m.key]
        # Models suited to the role come first; every other model is a fallback.
        return sorted(configured, key=lambda m: role not in m.roles)

    def _minute_tokens(self, m: Model) -> int:
        now = time.time()
        return sum(tokens for _, tokens in self.store.usage_since(m.id, now - 60))

    async def _call(self, m: Model, messages: list[dict], max_tokens: int,
                    log: Callable[[str, str], None]) -> tuple[str, str] | None:
        """One attempt. Returns (text, finish_reason), or None after recording why it failed."""
        def fail(seconds: float, reason: str) -> None:
            self.cooldown[m.id] = (time.time() + seconds, reason)
            log("failover", f"{m.id}: {reason}; trying another model")

        try:
            r = await self.client.post(
                f"{m.base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {m.key}"},
                json={"model": m.model, "messages": messages, "max_tokens": max_tokens, "temperature": 0.2},
            )
        except httpx.HTTPError as exc:
            fail(60, f"network error ({type(exc).__name__})")
            return None
        self.store.add_usage(m.id, estimate_tokens(messages))
        if r.status_code == 429:
            fail(_retry_after(r, 60), "rate limit or quota reached")
            return None
        if r.status_code in (401, 402, 403, 404):
            fail(3600, f"HTTP {r.status_code}: check the key and model name")
            return None
        if r.status_code >= 400:
            fail(60, f"HTTP {r.status_code}")
            return None
        try:
            data = r.json()
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
        except (ValueError, KeyError, IndexError, TypeError):
            fail(60, "malformed response")
            return None
        total = (data.get("usage") or {}).get("total_tokens")
        extra = (total or len(text) // 3) - estimate_tokens(messages)
        if extra > 0:  # count output tokens without counting a second request
            self.store.add_usage_tokens(m.id, extra)
        text = re.sub(r"(?s)^\s*<think>.*?</think>", "", text)
        if not text.strip():
            fail(30, "empty response")
            return None
        return text, choice.get("finish_reason") or "stop"

    async def complete(self, role: str, messages: list[dict], log: Callable[[str, str], None],
                       validate: Callable[[str], object] | None = None) -> object:
        """Return a validated completion, switching models on any failure.

        If a reply is cut off, the partial text is kept and whichever model is
        available next continues it.
        """
        partial = ""
        rejected: set[str] = set()
        for _ in range(30):
            request = messages
            if partial:
                request = messages + [{"role": "assistant", "content": partial},
                                      {"role": "user", "content": CONTINUE_PROMPT}]
            candidates = [m for m in self._candidates(role) if m.id not in rejected]
            if not candidates:
                if rejected:
                    raise NoModelAvailable("every configured model returned unusable output")
                raise NoModelAvailable(
                    "no provider API keys configured; set GEMINI_API_KEY, GROQ_API_KEY, "
                    "CEREBRAS_API_KEY, or OPENROUTER_API_KEY in the deployment environment, "
                    "backend/.env, or .env, then restart the service"
                )
            size = estimate_tokens(request)
            # TPM is a *rate limit*, not a model context window. Using it here
            # made small prompts look too large whenever no candidate existed or
            # a provider had a modest throughput quota.
            fitting = [(m, min(m.max_output, m.context_window - size - 200)) for m in candidates]
            fitting = [(m, out) for m, out in fitting if out >= 800]
            if not fitting:
                raise NoModelAvailable(
                    f"request (~{size} tokens) exceeds every configured model's context capacity"
                )
            rate_capable = [(m, out) for m, out in fitting if m.tpm >= size + 800]
            if not rate_capable:
                raise NoModelAvailable(
                    f"request (~{size} tokens) needs room for an 800-token reply, but every configured "
                    "model has too small a per-minute token quota"
                )
            # Reserve room for a useful reply when checking the rolling TPM quota.
            waits = [(self._wait_time(m, size + 800), i, m, out) for i, (m, out) in enumerate(rate_capable)]
            ready = [w for w in waits if w[0] == 0]
            if not ready:
                soonest = min(waits)[0]
                if soonest > self.max_wait:
                    reasons = {self.cooldown.get(m.id, (0, ""))[1] for _, _, m, _ in waits} - {""}
                    detail = f" ({'; '.join(sorted(reasons))})" if reasons else ""
                    raise QuotaExhausted(time.time() + soonest, f"all models are temporarily unavailable{detail}")
                log("wait", f"all models busy; waiting {soonest:.0f}s")
                await asyncio.sleep(soonest + 0.5)
                continue
            _, _, model, context_limited_output = ready[0]
            available_minute_tokens = model.tpm - self._minute_tokens(model) - size - 200
            max_tokens = min(context_limited_output, available_minute_tokens)
            if max_tokens < 800:
                # The clock can move between the readiness check and this point;
                # retry the scheduling pass rather than misreporting prompt size.
                await asyncio.sleep(0.5)
                continue
            result = await self._call(model, request, max_tokens, log)
            if result is None:
                continue
            text, finish = result
            log("model", f"{role} -> {model.id}")
            if finish == "length":
                partial += text
                log("checkpoint", f"{model.id} output was cut off; continuing from {len(partial)} characters")
                continue
            full = partial + text
            if validate is None:
                return full
            try:
                return validate(full)
            except ValueError as exc:
                log("failover", f"{model.id} gave unusable output ({exc}); trying another model")
                rejected.add(model.id)
                partial = ""
        raise QuotaExhausted(time.time() + 600, "too many failed attempts; pausing")
