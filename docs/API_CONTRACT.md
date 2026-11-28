# API Contract — drg-reimbursement-db

## 1. Architecture & Ports
- Backend Base URL: `http://127.0.0.1:8000`
- Frontend Dev URL: `http://127.0.0.1:5173` (proxy `/api` -> `http://127.0.0.1:8000`)
- OpenAPI Schema Export: `backend/docs/openapi.json`
- Health Check: `GET /health` -> `200 OK` `{"status": "ok"}`
- Request validation uses Pydantic v2 with `extra="forbid"`, a streamed byte cap before JSON parsing (`DRG_MAX_BODY_BYTES`, default `2097152`) and an exact CORS allowlist (`DRG_CORS_ORIGINS`). Schema errors omit submitted input values and unexpected field names.
- Error Envelope (`400` / `413` / `422` / `500`):
  ```json
  {
    "error": {
      "code": "VALIDATION_ERROR",
      "message": "Human-readable message",
      "details": {}
    }
  }
  ```

## 2. Endpoints

### `GET /health`
- Response `200 OK`: `{"status": "ok"}`

### `GET /api/v1/meta`
- Response `200 OK`: Engine metadata, supported MS-DRG versions (`v36`..`v43.1`), default version (`v43.1`), pinned upstream commit SHA, LRU cache statistics (`hits`, `misses`, `size`, `maxsize`), SQLite WAL database counts, and national base rate USD.

### `GET /api/v1/presets`
- Response `200 OK`: Curated zero-PHI inpatient presets covering surgical MCC elevation, HAC POA=`N` exclusion, multiple-trauma precedence, and CMS payment overrun scenarios.

### `POST /api/v1/group`
- Request (`extra="forbid"`):
  - `diagnoses: list[str]` (1+ ICD-10-CM codes when `procedures` empty; first item is principal diagnosis)
  - `procedures: list[str] = []` (ICD-10-PCS codes)
  - `poa: list[str] | dict[str, str] | None = None` (up to 64 indicators, `Y`, `N`, `U`, `W`, `1`)
  - `gender: "F" | "M" | "f" | "m" = "F"`
  - `is_alive: bool = True`
  - `discharge_status: str = "01"`
  - `version: str | None = None`
  - `service_date: str | None = None` (`YYYY-MM-DD`, overrides `version` if provided, within the bundled releases through 2026-09-30)
  - `submitted_charge_usd: float | None = None`
  - `hospital_payment_usd: float | None = None`
  - `geo_code: str = "National"`
  - `include_sensitivity: bool = True`
  - `include_upstream_parity: bool = True`
  - `include_permutations: bool = False`
- Response `200 OK`:
  - `drg_code`, `drg_title`, `mdc_code`, `mdc_title`, `version`, `is_surgical`, `is_medical`, `severity_tier`
  - `normalized_diagnoses`, `normalized_procedures`, `normalized_poa`, `pdx_truncated_from`, `unmapped_diagnoses`, `unmapped_procedures`, `matching_drgs`
  - `cms_benchmark` (`weight`, `expected_payment_usd`, `avg_covered_charge_usd`, `avg_total_payment_usd`, `avg_medicare_payment_usd`, `geo_code`, `benchmark_source`, `charge_variance_usd`, `payment_variance_usd`). The weight is a reference estimate. The source distinguishes the demo seed, historical imports and fallback.
  - `upstream_parity` (`checked`, `upstream_drg`, `exact_match`, `fast_latency_ms`, `upstream_latency_ms`, `speedup_ratio`)
  - `sensitivity` (`has_severity_elevation`, `baseline_tier`, `drivers`, `poa_exclusions`, `upcoding_risk_level`, `max_delta_payment_usd`)
  - `principal_permutations` (optional list of principal-diagnosis swap simulations)

### `POST /api/v1/cases/ingest`
- Request (`extra="forbid"`):
  - `cases: list[InpatientCaseInput]` (1..500 cases per call; each includes `encounter_key`, `patient_ref`, `diagnoses`, `procedures`, `poa`, `gender`, `is_alive`, `discharge_status`, `service_date`, `version`, `submitted_charge_usd`, `hospital_payment_usd`, `recorded_drg`, `geo_code`, `source_system`, `notes`)
  - `run_audit: bool = True`
- Response `200 OK`: Idempotent SQLite WAL upsert summary (`ingested_count`, `updated_count`, `skipped_invalid_count`, `alerts_generated`, `cmi`, `total_cases_in_db`, `elapsed_ms`, `sample_redacted_records`, `errors`). Sample case and error identifiers are pseudonymous.

### `GET /api/v1/cases/analytics`
- Query Params: `version?: str`, `source_system?: str`, `limit: int = 20`
- Response `200 OK`: Cohort CMI (mean of stored per-case reference weights), surgical vs medical split, MDC distribution, top MS-DRGs and pseudonymous cases with positive payment variance.

### `GET /api/v1/audit/upcoding`
- Query Params: `severity?: str`, `alert_type?: str`, `limit: int = 50`
- Response `200 OK`: Stored CC/MCC upcoding & POA/recorded-DRG compliance alerts and financial exposure summary.

### `POST /api/v1/audit/upcoding`
- Request (`extra="forbid"`): `AuditEncounterRequest` (`diagnoses`, `procedures`, `poa`, `gender`, `is_alive`, `discharge_status`, `version`, `service_date`, `recorded_drg`, `hospital_payment_usd`, `geo_code`, `patient_ref`, `notes`)
- Response `200 OK`: Counterfactual leave-one-out CC/MCC sensitivity analysis, POA exclusion audit, recorded-DRG mismatch check, and Safe-Harbor redacted payload preview.

### `GET /api/v1/benchmarks`
- Query Params: `drg_code?: str`, `geo_level?: str`, `geo_code?: str`, `q?: str`, `limit: int = 50`, `offset: int = 0`
- Response `200 OK`: Paginated reference rows, available geography levels and the discharge-weighted national mean for imported national records. The mean excludes demonstration seed rows and is zero until qualifying records exist.

### `POST /api/v1/benchmarks`
- Request (`extra="forbid"`): `BenchmarkIngestRequest` (`rows: list[CmsBenchmarkInput]`)
- Response `200 OK`: Upsert summary (`upserted_count`, `total_benchmarks`, `elapsed_ms`).

## 3. Environment Variables (`.env.example`)
- `DRG_DB_PATH`: SQLite WAL database file path (default `data/drg_reimbursement.sqlite3`)
- `DRG_DEFAULT_VERSION`: Default MS-DRG grouper version (default `v43.1`)
- `DRG_CACHE_MAXSIZE`: Bounded LRU cache capacity (default `4096`)
- `DRG_MAX_BODY_BYTES`: Pre-JSON streamed body byte limit (default `2097152`)
- `DRG_CORS_ORIGINS`: Comma-separated exact CORS origin allowlist
- `DRG_BASE_RATE_USD`: Reference scaling denominator in the reimbursement simulation (default `6624.50`)
- `MED_SEALED_BENCHMARK_DIR`: External sealed dataset directory for isolated benchmark evaluation (empty by default)
