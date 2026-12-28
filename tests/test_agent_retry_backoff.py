# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Tests for adaptive HTTP 429 retry-after backoff and cancelable cooldown."""
from __future__ import annotations

import pytest

from engine import agent_client, service_http


def test_chat_with_retry_honors_retry_after_and_rate_limit_retries(monkeypatch) -> None:
    agent_client._reset_rate_limit_cooldown()
    sleeps: list[float] = []
    calls = 0

    def fake_sleep(seconds: float, cancel_check) -> None:
        sleeps.append(seconds)
        agent_client._check_cancel(cancel_check)

    def fake_chat(*_args, **_kwargs) -> str:
        nonlocal calls
        calls += 1
        if calls <= 3:
            err = agent_client.AgentError("限流")
            err.code = "agent_rate_limited"
            err.retryable = True
            err.retry_after = 0.1 if calls == 1 else (30.0 if calls == 2 else None)
            raise err
        return "ok-after-rate-limit"

    monkeypatch.setattr(agent_client, "_sleep_cancelable", fake_sleep)
    monkeypatch.setattr(agent_client, "_chat", fake_chat)

    try:
        out = agent_client._chat_with_retry(
            {"agent_billing_mode": "byok"},
            "k",
            [{"role": "user", "content": "hi"}],
            cancel_check=None,
        )
        assert out == "ok-after-rate-limit"
        assert calls == 4
        # Retry 1: 0.1 clamped up to 0.5; Retry 2: 30.0 clamped down to 15.0; Retry 3: 1.5 * 2^2 = 6.0.
        assert 0.5 in sleeps
        assert 15.0 in sleeps
        assert 6.0 in sleeps
    finally:
        agent_client._reset_rate_limit_cooldown()


def test_chat_with_retry_does_not_retry_non_retryable_or_zero_retries(monkeypatch) -> None:
    agent_client._reset_rate_limit_cooldown()
    calls = 0

    def fake_chat_auth(*_args, **_kwargs) -> str:
        nonlocal calls
        calls += 1
        err = agent_client.AgentError("密钥无效")
        err.code = "agent_auth_failed"
        err.retryable = False
        raise err

    monkeypatch.setattr(agent_client, "_chat", fake_chat_auth)
    with pytest.raises(agent_client.AgentError):
        agent_client._chat_with_retry({}, "k", [{"role": "user", "content": "hi"}], cancel_check=None)
    assert calls == 1

    calls = 0

    def fake_chat_429(*_args, **_kwargs) -> str:
        nonlocal calls
        calls += 1
        err = agent_client.AgentError("限流")
        err.code = "agent_rate_limited"
        err.retryable = True
        raise err

    monkeypatch.setattr(agent_client, "_chat", fake_chat_429)
    with pytest.raises(agent_client.AgentError):
        agent_client._chat_with_retry(
            {}, "k", [{"role": "user", "content": "hi"}], cancel_check=None, retries=0,
        )
    assert calls == 1


def test_sleep_cancelable_interrupts_promptly(monkeypatch) -> None:
    ticks = 0

    def fake_sleep(_s: float) -> None:
        nonlocal ticks
        ticks += 1

    monkeypatch.setattr(agent_client.time, "sleep", fake_sleep)
    cancelled = {"flag": False}

    def check() -> bool:
        if ticks >= 2:
            cancelled["flag"] = True
        return cancelled["flag"]

    with pytest.raises(agent_client.AgentError, match="作业已取消"):
        agent_client._sleep_cancelable(10.0, check)
    assert ticks == 2


def test_chat_propagates_service_http_retry_after(monkeypatch) -> None:
    def fake_request_json(*_args, **_kwargs):
        raise service_http.ServiceHttpError(
            "http_429",
            "Too Many Requests",
            status=429,
            retryable=True,
            retry_after=4.5,
        )

    monkeypatch.setattr(service_http, "request_json", fake_request_json)
    with pytest.raises(agent_client.AgentError) as exc_info:
        agent_client._chat(
            {"agent_billing_mode": "byok", "agent_base_url": "https://example.com/v1"},
            "dummy-key",
            [{"role": "user", "content": "hello"}],
            cancel_check=None,
        )
    assert exc_info.value.code == "agent_rate_limited"
    assert exc_info.value.retryable is True
    assert exc_info.value.retry_after == pytest.approx(4.5)
