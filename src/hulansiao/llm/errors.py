"""LLMError subclasses, one per failure a user can act on differently.

Every instance carries a hint that names the setting to check (the API key variable, the
model variable or the base URL variable) without ever containing the key itself.
"""

from __future__ import annotations

from hulansiao.core.errors import LLMError


class LLMAuthError(LLMError):
    """The provider rejected the key (missing, invalid, revoked or without access)."""

    code = "llm_auth_error"


class LLMQuotaError(LLMError):
    """The account behind the key has no credit or quota left; retrying will not help."""

    code = "llm_quota_exhausted"


class LLMRateLimitError(LLMError):
    """The provider kept rate limiting the key after the allowed retries."""

    code = "llm_rate_limited"


class LLMModelNotFoundError(LLMError):
    """The configured model id does not exist or is not available to this key."""

    code = "llm_model_not_found"


class LLMRequestError(LLMError):
    """The provider rejected the request itself (bad parameter, too large, bad base URL)."""

    code = "llm_bad_request"


class LLMRefusalError(LLMError):
    """The provider declined to process the material (safety or moderation block)."""

    code = "llm_refused"


class LLMUnavailableError(LLMError):
    """The provider could not be reached, dropped the connection or reported an outage."""

    code = "llm_unavailable"


class LLMTimeoutError(LLMError):
    """No answer arrived within the configured timeout."""

    code = "llm_timeout"


class LLMResponseError(LLMError):
    """The provider answered, but with a payload that cannot be used."""

    code = "llm_bad_response"
