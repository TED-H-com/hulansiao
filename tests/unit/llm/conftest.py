"""Fixtures for the LLM adapter tests: an in-memory transport and a recorded, instant sleep."""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from hulansiao.llm.base import HttpOptions, RetryPolicy


@pytest.fixture
def sleeps() -> list[float]:
    return []


@pytest.fixture
def options(
    sleeps: list[float],
) -> Callable[[Callable[[httpx.Request], httpx.Response]], HttpOptions]:
    """HttpOptions that route every request to `handler` and record (not perform) sleeps."""

    def factory(handler: Callable[[httpx.Request], httpx.Response]) -> HttpOptions:
        return HttpOptions(
            transport=httpx.MockTransport(handler),
            retry=RetryPolicy(max_attempts=3, base_delay_s=1.0, max_retry_after_s=10.0),
            sleep=sleeps.append,
            jitter=lambda: 0.0,
        )

    return factory
