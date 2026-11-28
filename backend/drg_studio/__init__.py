"""drg_studio: Cached bit-exact MS-DRG engine, SQLite WAL reimbursement DB, and compliance."""

from __future__ import annotations

import sys
from pathlib import Path


def ensure_upstream_on_path() -> Path:
    """Ensure vendored unmodified upstream_baseline is importable as ``drgpy``."""
    upstream_dir = Path(__file__).resolve().parent.parent / "upstream_baseline"
    upstream_str = str(upstream_dir)
    if upstream_dir.is_dir() and upstream_str not in sys.path:
        sys.path.insert(0, upstream_str)
    return upstream_dir


ensure_upstream_on_path()

from drg_studio.audit import (  # noqa: E402
    UpcodingAuditor,
    redact_phi_record,
    redact_phi_text,
)
from drg_studio.database import DRGDatabase  # noqa: E402
from drg_studio.fast_drg import (  # noqa: E402
    MDC_TITLES,
    UPSTREAM_BASELINE_SHA,
    DRGGroupResult,
    DRGValidationError,
    FastDRGEngine,
    normalize_icd10_dx,
    normalize_icd10_pr,
)

__all__ = [
    "DRGDatabase",
    "DRGGroupResult",
    "DRGValidationError",
    "FastDRGEngine",
    "MDC_TITLES",
    "UPSTREAM_BASELINE_SHA",
    "UpcodingAuditor",
    "ensure_upstream_on_path",
    "normalize_icd10_dx",
    "normalize_icd10_pr",
    "redact_phi_record",
    "redact_phi_text",
]
