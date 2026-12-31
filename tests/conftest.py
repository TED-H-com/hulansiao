"""Suite-wide policy: tests marked `live` reach real third-party services and only run when
selected explicitly (`pytest -m live`); the default run stays offline."""

from __future__ import annotations

import signal
from collections.abc import Iterator

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if "live" in (config.getoption("markexpr") or ""):
        return
    skip_live = pytest.mark.skip(reason="live test: run with `pytest -m live`")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture
def terminal_sigint() -> Iterator[None]:
    """Launch children with terminal Ctrl+C behavior even if pytest is a background job."""
    if signal.getsignal(signal.SIGINT) != signal.SIG_IGN:
        yield
        return
    # An ignored signal survives exec. A Python handler resets to the default on exec,
    # allowing the child interpreter to install its usual KeyboardInterrupt handler.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
