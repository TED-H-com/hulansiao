"""Names vulture cannot see being used (frameworks, protocols, tests).

Section 1 is permanent. Section 2 lists core contracts whose callers arrive with the Wave 2
engines and Wave 3 entry points; every entry must be gone before the Phase 4 terminal gate
(scripts/check.sh is run with an empty section 2 there).
"""

from hulansiao.core import errors, models, numbers, options, ports, text
from hulansiao.engines import base
from hulansiao.service import config

# --- Section 1: permanent (framework hooks, test-only helpers) ---------------------------
models.FileLinesAnchor._ordered  # pydantic model validator
models.TextSpanAnchor._ordered  # pydantic model validator
models.ImageRegionAnchor._positive  # pydantic field validator
models.Finding._proof_required  # pydantic model validator
models.AuditReport._unique_ids  # pydantic model validator
ports.FixedClock  # deterministic clock for tests and reproducible fixture reports

# --- Section 2: contracts awaiting Wave 2 / Wave 3 callers (must be empty at Phase 4) -----
base.EngineContext.online
errors.LLMError
errors.BlockedDestinationError
errors.AuditTimeoutError
errors.OptionalDependencyError
ports.SystemClock.today
ports.Fetcher.post
text.clean_whitespace
text.split_sentences
text.find_all
ports.RepoCloner.clone
ports.PageCapturer.capture
ports.FrameExtractor.frames
ports.LLMClient.complete
ports.LLMClient.stream
numbers.Period.months
numbers.Period.days
numbers.parse_quantities
numbers.ratio
config.Settings.db_path
config.Settings.provider
options.service_url
from hulansiao.net import http as net_http  # noqa: E402

net_http.HttpFetcher.with_cancel
from hulansiao.store import audits as store_audits  # noqa: E402

store_audits.AuditStore.http_cache
store_audits.AuditStore.save_report
store_audits.AuditStore.get_report
store_audits.AuditStore.list_reports
store_audits.AuditStore.delete_report
store_audits.AuditStore.purge_cache
store_audits.AuditStore.stats
