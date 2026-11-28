# Usage Guide — drg-reimbursement-db

## 1. Python SDK Usage

### Grouping & Parity Verification
```python
from drg_studio.fast_drg import FastDRGEngine

engine = FastDRGEngine(version="v43.1", cache_maxsize=4096)
result = engine.group_case(
    ["M17.11", "A41.9", "I10"],
    ["0SRC0J9"],
    poa=["Y", "Y", "Y"],
    gender="F",
)
print(result.drg_code, result.severity_tier, result.latency_ms)

upstream_drg, upstream_ms = engine.compare_with_upstream(
    result.normalized_diagnoses,
    result.normalized_procedures,
    gender="F",
    poa=list(result.normalized_poa),
)
```

### SQLite WAL Cohort Ingestion & Counterfactual Audit
```python
from drg_studio.database import DRGDatabase
from drg_studio.fast_drg import FastDRGAllVers

db = DRGDatabase("data/drg_reimbursement.sqlite3")
mgr = FastDRGAllVers()
summary = db.ingest_cases(
    [
        {
            "encounter_key": "HADM-1001",
            "patient_ref": "SUBJ-01",
            "diagnoses": ["I21.A1", "E08.00", "D62"],
            "procedures": [],
            "poa": ["Y", "N", "Y"],
            "gender": "M",
            "recorded_drg": "280",
        }
    ],
    mgr,
)
print(summary["cmi"], summary["alerts_generated"])
```

## 2. Web Console Workflow
1. **MS-DRG Grouper**: Click any preset chip or edit ICD-10-CM/PCS codes. Toggle `POA=Y/N/U` chips directly to observe live MS-DRG downgrades and HAC exclusions.
2. **Upcoding Audit** uses a recorded MS-DRG and synthetic note to demonstrate HAC mismatches and known-identifier filtering.
3. **Cohort CMI**: Ingest the sample inpatient cohort idempotently into SQLite WAL and inspect CMI, MDC shares, and payment overrun rows.
4. **CMS Benchmarks** supports MS-DRG descriptions and geography filtering. The national mean weights each imported national row by its discharge count.

## 3. Environment Configuration
Copy `.env.example` to `.env` to customize `DRG_DB_PATH`, `DRG_DEFAULT_VERSION`, `DRG_CACHE_MAXSIZE`, `DRG_MAX_BODY_BYTES`, `DRG_CORS_ORIGINS`, or `DRG_BASE_RATE_USD`.
