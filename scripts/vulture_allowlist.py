"""Names vulture cannot see being used (frameworks, protocols, tests).

Section 1 is permanent. Section 2 lists core contracts whose callers arrive with the Wave 2
engines and Wave 3 entry points; every entry must be gone before the Phase 4 terminal gate
(scripts/check.sh is run with an empty section 2 there).
"""

from hulansiao.cli import app
from hulansiao.core import errors, models, numbers, ports, text
from hulansiao.engines import base
from hulansiao.service import config

# --- Section 1: permanent (framework hooks, test-only helpers) ---------------------------
models.FileLinesAnchor._ordered  # pydantic model validator
models.TextSpanAnchor._ordered  # pydantic model validator
models.ImageRegionAnchor._positive  # pydantic field validator
models.Finding._proof_required  # pydantic model validator
models.AuditReport._unique_ids  # pydantic model validator
app.check  # typer command
ports.FixedClock  # deterministic clock for tests and reproducible fixture reports

# --- Section 2: contracts awaiting Wave 2 / Wave 3 callers (must be empty at Phase 4) -----
base.EngineContext.online
errors.HulansiaoError.to_dict
errors.ConfigError
errors.LLMError
errors.BlockedDestinationError
errors.AuditTimeoutError
errors.OptionalDependencyError
ports.SystemClock.today
ports.CancelToken.cancelled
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
config.load_settings
config.Settings.db_path
config.Settings.provider
config.ProviderSettings.configured
