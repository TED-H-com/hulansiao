"""Keys of EngineContext.options, filled by the service layer from Settings.

Engines read external service base URLs and user-supplied identifiers through these keys
instead of importing settings, so one engine runs unchanged in the CLI, web app, MCP server
and Pyodide. A missing service URL means "do not call that service" (offline-safe).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

SERVICE_PREFIX: Final = "service."
COFACTS_APP_ID: Final = "cofacts.app_id"
COFACTS_APP_SECRET: Final = "cofacts.app_secret"  # noqa: S105 - option name
GOOGLE_FACTCHECK_API_KEY: Final = "google_factcheck.api_key"
OFFICIAL_DATA: Final = "official.data"
FACTCHECK_REPORTS: Final = "factcheck.reports"
#: Opt-in searches of fact-check sites that have no API, comma separated ("tfc", "mygopen").
FACTCHECK_SITES: Final = "factcheck.sites"
MBFC_CSV: Final = "mbfc.csv"
CONTACT_EMAIL: Final = "contact.email"
USER_AGENT: Final = "http.user_agent"


def service_key(name: str) -> str:
    """Option key holding the base URL of an external service, e.g. ``service.crossref``."""
    return f"{SERVICE_PREFIX}{name}"


def service_url(options: Mapping[str, str], name: str) -> str | None:
    """Base URL of the named service without a trailing slash, or None when not configured."""
    value = options.get(service_key(name), "").strip().rstrip("/")
    return value or None
