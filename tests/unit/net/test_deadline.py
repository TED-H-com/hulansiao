"""net.deadline on its own: the pause between attempts, a cancel that also stops at the
deadline, and a DeadlineTransport that goes through a proxy."""

from __future__ import annotations

import math
import ssl
import threading
import time

import httpx
import pytest

from hulansiao.core.errors import AuditCancelledError
from hulansiao.core.ports import CancelToken
from hulansiao.net.deadline import DeadlineTransport, attempt_deadline, pause
from hulansiao_testkit.llm_server import LoopbackProvider

#: Generous bound for a cancel to take effect on a heavily loaded machine.
PROMPT_S = 5.0
LIMITS = httpx.Limits(max_connections=4, max_keepalive_connections=0)


class _LimitReachedError(Exception):
    """Raised by StopsAt once its moment has come."""


class StopsAt:
    """A cancel that says stop once time.monotonic() reaches `moment`, like the audit limit."""

    def __init__(self, moment: float) -> None:
        self.moment = moment

    def raise_if_cancelled(self) -> None:
        if time.monotonic() >= self.moment:
            raise _LimitReachedError


def cancel_after(token: CancelToken, seconds: float) -> threading.Timer:
    timer = threading.Timer(seconds, token.cancel, args=("cancelled by user",))
    timer.daemon = True
    timer.start()
    return timer


def test_a_pause_outside_an_attempt_sleeps_its_time() -> None:
    tick = time.monotonic()
    pause(0.05)
    assert time.monotonic() - tick >= 0.05


def test_a_pause_inside_an_attempt_ends_at_its_time_when_nothing_cancels() -> None:
    tick = time.monotonic()
    with attempt_deadline(math.inf, CancelToken()):
        pause(0.3)
    assert time.monotonic() - tick >= 0.3


def test_a_cancel_ends_a_pause() -> None:
    token = CancelToken()
    timer = cancel_after(token, 0.2)
    tick = time.monotonic()
    with attempt_deadline(math.inf, token), pytest.raises(AuditCancelledError):
        pause(60)
    timer.join()
    assert time.monotonic() - tick < PROMPT_S


@pytest.mark.sockets
def test_a_cancel_that_stops_at_the_deadline_is_raised_rather_than_a_timeout() -> None:
    transport = DeadlineTransport(ssl.create_default_context(), LIMITS)
    with LoopbackProvider() as provider, httpx.Client(transport=transport) as client:
        moment = time.monotonic() + 0.5
        with attempt_deadline(moment, StopsAt(moment)), pytest.raises(_LimitReachedError):
            client.post(f"{provider.url}/api/chat", content=b"{}")
        assert provider.hung_up.wait(PROMPT_S), "the connection stayed open"


@pytest.mark.sockets
def test_a_request_through_a_proxy_ends_on_cancel() -> None:
    token = CancelToken()
    with LoopbackProvider() as proxy:
        transport = DeadlineTransport(
            ssl.create_default_context(), LIMITS, proxy=httpx.Proxy(proxy.url)
        )
        with httpx.Client(transport=transport) as client:
            timer = cancel_after(token, 0.3)
            tick = time.monotonic()
            with attempt_deadline(math.inf, token), pytest.raises(AuditCancelledError):
                client.post("http://llm.fictional.test:11434/api/chat", content=b"{}")
            timer.join()
            assert time.monotonic() - tick < PROMPT_S
            assert proxy.hung_up.wait(PROMPT_S), "the connection to the proxy stayed open"
    assert [head.split("\r\n")[0] for head in proxy.heads] == [
        "POST http://llm.fictional.test:11434/api/chat HTTP/1.1"
    ]


def test_a_transport_takes_http_proxies_only() -> None:
    socks = httpx.Proxy("socks5://proxy.fictional.test:1080")
    with pytest.raises(ValueError, match="a socks5 proxy is not supported here"):
        DeadlineTransport(ssl.create_default_context(), LIMITS, proxy=socks)
