"""Names vulture cannot see being used: framework hooks and test-only helpers."""

from hulansiao.core import models, ports

models.Frozen._valid_unicode  # pydantic model validator
models.FileLinesAnchor._ordered  # pydantic model validator
models.TextSpanAnchor._ordered  # pydantic model validator
models.ImageRegionAnchor._positive  # pydantic field validator
models.Finding._proof_required  # pydantic model validator
models.AuditReport._unique_ids  # pydantic model validator
ports.FixedClock  # deterministic clock for tests and reproducible fixture reports
