"""Error hierarchy. Every error carries a stable code, a user-facing message and a hint.

Entry points map these to exit codes (CLI), HTTP statuses (web) and MCP tool errors.
"""

from __future__ import annotations

from typing import ClassVar


class HulansiaoError(Exception):
    """Base class for all expected failures."""

    code: ClassVar[str] = "internal_error"
    exit_code: ClassVar[int] = 1
    http_status: ClassVar[int] = 500

    def __init__(self, message: str, *, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


class InputError(HulansiaoError):
    """The target cannot be audited as given (missing file, unsupported type, bad id)."""

    code = "input_error"
    exit_code = 2
    http_status = 400


class UnsupportedTargetError(InputError):
    code = "unsupported_target"
    http_status = 415


class LimitExceededError(InputError):
    """The input is larger or more deeply packed than the configured safety limits."""

    code = "limit_exceeded"
    http_status = 413


class NotFoundError(InputError):
    """A referenced record (audit, report, job) does not exist or has expired."""

    code = "not_found"
    http_status = 404


class NotReadyError(InputError):
    """The record exists but is not in a state that allows the request yet."""

    code = "not_ready"
    http_status = 409


class UnsafeInputError(InputError):
    """The input uses a construct that is never legitimate here (XML entities, path escapes)."""

    code = "unsafe_input"
    http_status = 422


class ConfigError(HulansiaoError):
    code = "config_error"
    exit_code = 3
    http_status = 500


class StoreError(ConfigError):
    """The local audit store (SQLite file) is damaged, unwritable, full or from a newer version."""

    code = "store_error"


class NetworkError(HulansiaoError):
    code = "network_error"
    exit_code = 4
    http_status = 502


class BlockedDestinationError(NetworkError):
    """A URL resolved to a private, loopback or otherwise forbidden address."""

    code = "blocked_destination"
    http_status = 403


class UpstreamError(NetworkError):
    """A third-party service answered with an error or an unusable payload."""

    code = "upstream_error"


class LLMError(UpstreamError):
    code = "llm_error"


class BusyError(HulansiaoError):
    """The service is shutting down or already has as much queued work as it accepts."""

    code = "busy"
    http_status = 503


class AuditCancelledError(HulansiaoError):
    code = "cancelled"
    exit_code = 130
    http_status = 499


class AuditTimeoutError(HulansiaoError):
    code = "timeout"
    exit_code = 5
    http_status = 504


class OptionalDependencyError(HulansiaoError):
    """A feature needs an optional extra or an external binary that is not installed."""

    code = "missing_optional_dependency"
    exit_code = 6
    http_status = 501
