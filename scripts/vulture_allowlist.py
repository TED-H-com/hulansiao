"""Names vulture cannot see being used (frameworks, protocols, tests).

Section 1 is permanent. Section 2 lists core contracts whose callers arrive with the Wave 2
engines and Wave 3 entry points; every entry must be gone before the Phase 4 terminal gate
(scripts/check.sh is run with an empty section 2 there).
"""

from hulansiao.core import errors, models, numbers, ports, text
from hulansiao.engines import base

# --- Section 1: permanent (framework hooks, test-only helpers) ---------------------------
models.FileLinesAnchor._ordered  # pydantic model validator
models.TextSpanAnchor._ordered  # pydantic model validator
models.ImageRegionAnchor._positive  # pydantic field validator
models.Finding._proof_required  # pydantic model validator
models.AuditReport._unique_ids  # pydantic model validator
ports.FixedClock  # deterministic clock for tests and reproducible fixture reports

# --- Section 2: contracts awaiting Wave 2 / Wave 3 callers (must be empty at Phase 4) -----
base.EngineContext.online
errors.OptionalDependencyError
numbers.Period.days
ports.RepoCloner.clone
ports.PageCapturer.capture
text.clean_whitespace
text.find_all
from hulansiao.engines import adversarial  # noqa: E402

adversarial.interrogate
from hulansiao.mock_upstream import scholarly  # noqa: E402

scholarly.routes  # mounted by the Local Mock Upstream server
