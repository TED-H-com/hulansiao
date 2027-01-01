"""Bring your own key: an LLM client built for one audit or one question from a provider key
the user supplies with the request, under exactly the rules HULANSIAO_LLM follows
(adapters.check_provider, adapters.client_for).

Only the provider name, the key and an optional model name come from the request; base URLs
always come from the server's settings. Offline mode allows a loopback provider only, and
behind the Local Mock Upstream the mock key is sent instead of the user's. The key lives in the
one-off client (a repr-safe Secret) and in OwnKeyLLM, which scrubs it from any text the caller
is about to show or keep. Validation errors never quote the key or the model name.
"""

from __future__ import annotations

import re
import sys
import threading
from collections.abc import Iterator
from dataclasses import replace
from typing import Final

from hulansiao.core.errors import ConfigError, InputError
from hulansiao.core.ports import LLMRequest, LLMResponse
from hulansiao.llm.base import Secret, scrub
from hulansiao.service.adapters import ClosableLLM, check_provider, client_for, keyed_provider
from hulansiao.service.config import LLM_PROVIDERS, PROVIDER_ENDPOINTS, Settings

MAX_KEY_CHARS: Final = 512
MAX_MODEL_CHARS: Final = 200
#: Printable ASCII without spaces: what every provider's keys are made of, and what an HTTP
#: header carries without escaping.
_KEY: Final = re.compile(r"[!-~]+")
_MODEL: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]*")


class LLMNotAllowedError(InputError):
    """The server's settings forbid sending the material to the chosen provider."""

    code = "llm_not_allowed"
    http_status = 409


class OwnKeyLLM:
    """A one-off client holding a user's own key. It answers as the adapter it wraps, removes
    the key from any text with scrub(), and closes its connections once (thread-safe; later
    calls do nothing)."""

    def __init__(
        self, client: ClosableLLM, key: Secret | None, *, keyed_review: bool = False
    ) -> None:
        self.keyed_review = keyed_review and key is not None
        self.provider = client.provider
        self.model = client.model
        self._client = client
        self._key = key
        self._lock = threading.Lock()
        self._closed = False

    def complete(self, request: LLMRequest) -> LLMResponse:
        return self._client.complete(request)

    def stream(self, request: LLMRequest) -> Iterator[str]:
        return self._client.stream(request)

    def scrub(self, text: str) -> str:
        """`text` without the key, whole or in the fragments providers echo, and with runs of
        whitespace collapsed; nothing is cut off."""
        return scrub(text, self._key, limit=sys.maxsize)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._client.close()

    def __repr__(self) -> str:
        return f"OwnKeyLLM({self._client!r})"


def own_key_llm(
    settings: Settings, provider: str, *, key: str | None = None, model: str | None = None
) -> OwnKeyLLM:
    """The client for `provider` with the user's `key` and `model` (the server's default model
    when None or empty). The caller closes it when its audit or question ends.

    Raises InputError (400) for an unknown provider, a malformed key or model name, or a
    keyed provider without a key, and LLMNotAllowedError (409, with the message the command
    line prints for HULANSIAO_LLM) when offline mode keeps the material on this machine.
    """
    name = provider.strip().lower()
    available = [known for known in LLM_PROVIDERS if known in settings.providers]
    if name not in available:
        raise InputError(
            "unknown LLM provider", hint=f"Choose one of: {', '.join(available) or 'none'}."
        )
    secret = _checked_key(key)
    chosen_model = _checked_model(model, secret)
    keyed = PROVIDER_ENDPOINTS[name][0] is not None
    if secret is None and keyed and settings.mock_upstream is None:
        raise InputError(
            f"the {name} provider needs an API key",
            hint=f"Enter your own {name} API key, or choose ollama, which needs none.",
        )
    base = settings.providers[name]
    chosen = replace(
        base,
        model=chosen_model or base.model,
        api_key=secret.reveal() if secret is not None else None,
    )
    try:
        check_provider(chosen, settings)
    except ConfigError as exc:
        raise LLMNotAllowedError(exc.message, hint=exc.hint) from None
    return OwnKeyLLM(
        client_for(chosen, settings), secret, keyed_review=keyed_provider(chosen, settings)
    )


def _checked_key(key: str | None) -> Secret | None:
    value = (key or "").strip()
    if not value:
        return None
    if len(value) > MAX_KEY_CHARS or _KEY.fullmatch(value) is None:
        raise InputError(
            "the API key is not usable",
            hint=f"A key is 1 to {MAX_KEY_CHARS} printable ASCII characters without spaces; "
            "paste it again.",
        )
    return Secret(value)


def _checked_model(model: str | None, key: Secret | None) -> str:
    value = (model or "").strip()
    if not value:
        return ""
    if key is not None and key.reveal() in value:
        raise InputError(
            "the model field holds the API key",
            hint="Put the key in the key field, and a model name or nothing in the model field.",
        )
    if len(value) > MAX_MODEL_CHARS or _MODEL.fullmatch(value) is None:
        raise InputError(
            "the model name is not usable",
            hint=f"A model name is up to {MAX_MODEL_CHARS} letters, digits and . _ : / @ + - "
            "characters; leave it empty for the server's default.",
        )
    return value
