"""The one place an entry point (CLI, web app, MCP server) turns Settings into an AuditService."""

from __future__ import annotations

from hulansiao.core.limits import DEFAULT_LIMITS, Limits
from hulansiao.service.audit import AuditService
from hulansiao.service.config import Settings, engine_options


def build_service(settings: Settings, *, limits: Limits = DEFAULT_LIMITS) -> AuditService:
    """An AuditService with the engine options and time limit that `settings` ask for."""
    return AuditService(
        limits=limits,
        options=engine_options(settings),
        timeout_s=settings.audit_timeout_s,
    )
