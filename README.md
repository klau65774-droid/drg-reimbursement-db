# drg-reimbursement-db

**English** | [中文文档](README.zh.md) | [API Contract](docs/API_CONTRACT.md) | [Usage Guide](docs/USAGE_GUIDE.md) | [Datasets](datasets/README.md)

**drg-reimbursement-db** upgrades [yubin-park/drgpy](https://github.com/yubin-park/drgpy) (Apache-2.0, pinned unmodified at commit `e70d7a0388ec55b6de40cdebe46f9d9d15361d70`) into a **CPU-only, local-first Medicare MS-DRG grouping engine, SQLite WAL reimbursement benchmark database, and CC/MCC upcoding compliance workbench**.

---

## Architecture

```mermaid
flowchart LR
    UI["React + Vite Console<br/>(Apple-grade UX & light-dark tokens)"] -->|/api/v1/*| API["FastAPI Service<br/>(extra=forbid, pre-JSON 413 guard)"]
    API --> FAST["FastDRGEngine<br/>(Shared CompiledDRGIndex + Bounded LRU)"]
    API --> BASE["Upstream drgpy<br/>(Unmodified Baseline Parity Check)"]
    API --> AUDIT["UpcodingAuditor<br/>(Leave-One-Out CC/MCC + POA N/U + Safe-Harbor)"]
    FAST --> DB["SQLite WAL Database<br/>(inpatient_cases, cms_drg_benchmarks, upcoding_alerts)"]
    AUDIT --> DB
```

### Core Capabilities
1. **Cached Batch-Accelerated Bit-Exact MS-DRG Engine (`backend/drg_studio/fast_drg.py`)**:
   - Replaces per-instance `.json.xz` decompression and runtime string splitting with a process-shared immutable `CompiledDRGIndex` (`v36`–`v43.1`), pre-partitioned PDX/SDX/multi-procedure/ORPCS feature tuples, active-MDC dispatch, incremental severity-exclusion convergence, and a bounded thread-safe LRU cache.
   - Enforces `python -O`-safe explicit validation (`DRGValidationError`) and strict ICD-10-CM/PCS normalization (`strip`, `.upper()`, dot removal) while preserving **100% MS-DRG / MDC parity** with unmodified `yubin-park/drgpy`.
2. **SQLite WAL Reimbursement & CMS Benchmark Database (`backend/drg_studio/database.py`)**:
   - ACID schema (`inpatient_cases`, `case_diagnoses`, `case_procedures`, `drg_assignments`, `cms_drg_benchmarks`, `upcoding_alerts`) with composite indexes and idempotent `ingest_cases` / `ingest_cms_benchmarks`.
   - Computes cohort **Case Mix Index (CMI)**, MDC breakdown, surgical vs. medical split, and **CMS Official MS-DRG Payment Comparison** across National and State reference tables.
3. **CC/MCC Upcoding Sensitivity & Compliance Auditor (`backend/drg_studio/audit.py`)**:
   - Leave-one-out counterfactual analysis isolating secondary diagnoses that drive MCC or CC tier elevation and quantifying exact weight and USD reimbursement deltas.
   - Verifies CMS Hospital-Acquired Condition (HAC) `POA=N`/`U` exclusions and scrubs exported records via pattern-based PHI redaction.
4. **Interactive Workbench (`frontend/`)**:
   - Four keyboard-navigable views (`MS-DRG Grouper`, `Upcoding Audit`, `Cohort CMI`, `CMS Benchmarks`) with FOUC-free `light-dark()` theming, `inert` collapsed disclosures, animated `tabular-nums` counters, and `1440 / 768 / 375` responsive layouts.

---

## Verified 3-Tier Benchmark Results (`docs/test_metrics.json`)

Measured locally on Windows CPU (`generated_at_utc: 2026-11-28T07:40:22Z`, `overall_pass: true`, `all_gates_passed: true`) using sealed external datasets (**MIMIC-IV Clinical Database Demo v2.2** ODbL v1.0 & **CMS Medicare Inpatient Hospitals by Geography and Service** Public Domain):

### Tier 1 — MS-DRG `v43.1` Parity & Throughput (MIMIC-IV Demo, 123 ICD-10 Admissions)
| Metric | Unmodified `drgpy` Baseline | `FastDRGEngine` | Result / Delta |
| :--- | :---: | :---: | :--- |
| **MS-DRG Exact Parity** | `123 / 123` | `123 / 123` | **`100.0%` bit-exact** |
| **Cold Engine Reuse + 1st Group** | `231.285 ms` | `0.201 ms` | **`1,150.67x` faster** |
| **Uncached 123-Case Batch** *(w/ strict ICD-10 audit)* | `7.607 ms` (`p50 0.0534`) | `7.802 ms` (`p50 0.0569`) | `0.98x` (`p95 0.1282 ms`) |
| **5-Round Cached Cohort Replay** (`492` hits / `123` misses) | `26.042 ms` | `8.877 ms` | **`2.93x` faster** |
| **Hospital `HCFA` DRG Concordance** (`99` comparable stays) | — | `80` exact / `86` same MDC | `80.81%` exact, `86.87%` MDC |

### Tier 2 — CMS Benchmark Ingestion & SQLite WAL CMI Analytics
| Metric | Verified Result |
| :--- | :--- |
| **CMS Public `cms_inpatient_drg_geo.csv` Ingestion** | **`26,571` rows** (`767` DRGs × `52` geos) in **`294.165 ms`** (`26,572` total rows, discharge-weighted national mean `$18,728.28`) |
| **MIMIC-IV SQLite WAL Cohort Ingestion** | **`123` admissions** ingested & audited in **`445.855 ms`** |
| **Cohort Case Mix Index (CMI) & Split** | **`3.3043` CMI**, **`29.27%` surgical**, **`10` MDCs** |
| **CMS Payment Overrun Detection** | **`18` overrun cases (`14.63%`)**, **`$69,046.09`** net variance |

### Tier 3 — Compliance Audit, Safe-Harbor PHI & Hardening
| Check | Verified Result |
| :--- | :--- |
| **CC/MCC Counterfactual Severity Drivers** | **`25`** sensitivity-driver cases isolated across MIMIC-IV Demo |
| **HAC `POA=N`/`U` Exclusion Guard** | **PASS** (`poa_hac_guard_passed: true`) |
| **`python -O` Explicit Validation** | **PASS** (`python_o_validation_safe: true`) |
| **Safe-Harbor PHI Redaction** (`15` PHI vs `15` benign decoys) | **`100.0%` recall**, **`0.0%` benign decoy FPR** |
| **SQLite WAL Concurrent Idempotency & FastAPI Bounds** | **PASS** (`sqlite_wal_concurrent_idempotent: true`, `413`/`422` enforced) |

---

CMS v43.1 applies from April 1 to September 30, 2026. The geography data provides historical observed payments. The app calculates reference weight from those payments or a demonstration seed, and cohort CMI is the mean of stored reference weights. Official RW, geometric mean stay and arithmetic mean stay are published in IPPS Table 5. [CMS grouper releases](https://www.cms.gov/medicare/payment/prospective-payment-systems/acute-inpatient-pps/ms-drg-classifications-and-software), [FY 2026 IPPS Table 5](https://www.cms.gov/medicare/payment/prospective-payment-systems/acute-inpatient-pps/fy-2026-ipps-final-rule-home-page)

The [independent audit and test report](docs/AUDIT_AND_TEST_REPORT.md) records the tested changes and release gates.

## Console Screenshots (12-Matrix Live Browser QA Verified)

| Desktop Dark (`1440×900`) — Grouper | Desktop Light (`1440×900`) — Upcoding Audit |
| :---: | :---: |
| ![Grouper Dark](docs/screenshots/01-desktop-dark-grouper.png) | ![Audit Light](docs/screenshots/02-desktop-light-audit.png) |

| Desktop Dark (`1440×900`) — Cohort CMI | Desktop Light (`1440×900`) — CMS Benchmarks |
| :---: | :---: |
| ![Cohort Dark](docs/screenshots/03-desktop-dark-cohort.png) | ![Benchmarks Light](docs/screenshots/04-desktop-light-benchmarks.png) |

| Tablet (`768×900`) | Mobile (`375×812`) |
| :---: | :---: |
| ![Tablet Grouper](docs/screenshots/05-tablet-768-grouper.png) | ![Mobile Grouper](docs/screenshots/06-mobile-375-grouper.png) |

---

## REST API Surface

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `GET` | `/health` | Service health probe (`{"status": "ok"}`) |
| `GET` | `/api/v1/meta` | Supported versions (`v36`–`v43.1`), pinned baseline SHA, cache & DB stats |
| `GET` | `/api/v1/presets` | Zero-PHI curated clinical inpatient scenarios |
| `POST` | `/api/v1/group` | MS-DRG grouping, CMS benchmark quote, CC/MCC sensitivity & upstream parity |
| `POST` | `/api/v1/cases/ingest` | Idempotent SQLite WAL inpatient batch ingestion with Safe-Harbor redaction |
| `GET` | `/api/v1/cases/analytics` | Cohort CMI, MDC distribution, surgical split & CMS payment overrun table |
| `GET` | `/api/v1/audit/upcoding` | Query stored CC/MCC, POA HAC, and recorded-DRG mismatch alerts |
| `POST` | `/api/v1/audit/upcoding` | On-demand counterfactual upcoding & Safe-Harbor PHI scrubbing probe |
| `GET` | `/api/v1/benchmarks` | Paginated search across CMS MS-DRG National/State reimbursement rates |
| `POST` | `/api/v1/benchmarks` | Ingest `cms_inpatient_drg_geo` benchmark rows into SQLite WAL |

---

## 3-Step Quickstart (Windows PowerShell / CPU-Only)

### 1. Create Virtual Environment & Install Backend
```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe -e .\backend[dev]
```

### 2. Run Verification Suites
```powershell
.venv\Scripts\python.exe -m ruff check --config backend\pyproject.toml backend\drg_studio tests\backend benchmarks\run_isolated_eval.py
.venv\Scripts\python.exe -m mypy --config-file backend\pyproject.toml backend\drg_studio tests\backend benchmarks\run_isolated_eval.py
.venv\Scripts\python.exe -m pytest tests\backend -v
.venv\Scripts\python.exe -m pytest backend\upstream_baseline\tests -q
```

### 3. Launch Backend & Frontend Locally
```powershell
# Terminal 1 (Backend :8000)
.venv\Scripts\python.exe -m uvicorn drg_studio.api:app --host 127.0.0.1 --port 8000

# Terminal 2 (Frontend :5173)
cd frontend
npm install
npm test
npm run build
npm run dev
```

See [datasets/README.md](datasets/README.md) for dataset URLs, licenses, and reproduction instructions.

---

## License & Upstream Attribution

Licensed under the **Apache License 2.0** (see [LICENSE](LICENSE)).
Includes unmodified upstream baseline `yubin-park/drgpy` (`Copyright 2019 Yubin Park`, Apache-2.0) vendored under `backend/upstream_baseline/`.
