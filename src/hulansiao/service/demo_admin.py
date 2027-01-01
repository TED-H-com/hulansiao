"""Local operator controls for the budget shared with the excerpt gateway."""

from __future__ import annotations

import hmac
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from hulansiao.core.errors import ConfigError
from hulansiao.service.demo import DemoError, demo_budget
from hulansiao.store.demo import DemoBudget, QuotaConflictError, QuotaLimits, QuotaState


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class _Inspect(_Command):
    action: Literal["inspect"]


class _Change(_Command):
    revision: int = Field(ge=0, le=2**63 - 1)


class _Configure(_Change):
    action: Literal["configure"]
    daily: int
    per_client: int
    concurrent: int
    paused: bool


class _Reset(_Change):
    action: Literal["reset"]
    confirm: Literal["RESET"]
    day: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    spent: int = Field(ge=0)


_COMMAND = TypeAdapter(_Inspect | _Configure | _Reset)


@dataclass(frozen=True)
class DemoAdmin:
    budget: DemoBudget
    _token: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> DemoAdmin:
        token = env.get("HULANSIAO_DEMO_ADMIN_TOKEN", "")
        if not re.fullmatch("[!-~]{32,256}", token):
            raise ConfigError("Set HULANSIAO_DEMO_ADMIN_TOKEN to 32-256 random ASCII characters")
        return cls(demo_budget(env), token)

    def authenticate(self, value: str) -> None:
        if not hmac.compare_digest(value.encode(), f"Bearer {self._token}".encode()):
            raise DemoError(403, "access_denied")

    def execute(self, body: dict[str, object]) -> QuotaState:
        try:
            command = _COMMAND.validate_python(body)
            if isinstance(command, _Inspect):
                return self.budget.overview()
            if isinstance(command, _Configure):
                limits = QuotaLimits(command.daily, command.per_client, command.concurrent)
                return self.budget.configure(command.revision, limits, paused=command.paused)
            return self.budget.reset(command.revision, day=command.day, spent=command.spent)
        except ValueError:
            raise DemoError(400, "invalid_command") from None
        except QuotaConflictError:
            raise DemoError(409, "refresh_required") from None
        except sqlite3.Error:
            raise DemoError(503, "quota_unavailable") from None
