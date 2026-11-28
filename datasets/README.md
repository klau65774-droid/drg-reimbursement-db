# Datasets & Reproducibility Guide

`drg-reimbursement-db` strictly separates small committed smoke fixtures (`datasets/sample/`) from full external blind evaluation datasets (`MED_SEALED_BENCHMARK_DIR`, kept outside Git under `datasets/raw/` or an external directory).

## 1. Committed Smoke Sample Fixtures (`datasets/sample/`)
- `sample_mimic_encounters.json`: 8 minimized, synthetic/de-identified inpatient encounters using MIMIC-IV Demo column conventions (`subject_id`, `hadm_id`, `diagnoses`, `procedures`, `poa`, `gender`, `is_alive`, `recorded_drg`, `submitted_charge_usd`, `hospital_payment_usd`).
- `sample_cms_benchmarks.csv`: 12 sample rows following the CMS Medicare Inpatient Hospitals by Geography and Service CSV schema (`Rndrng_Prvdr_Geo_Lvl`, `Rndrng_Prvdr_Geo_Cd`, `Rndrng_Prvdr_Geo_Desc`, `DRG_Cd`, `DRG_Desc`, `Tot_Dschrgs`, `Avg_Submtd_Cvrd_Chrg`, `Avg_Tot_Pymt_Amt`, `Avg_Mdcr_Pymt_Amt`).

## 2. Full External Blind Datasets (Uncontaminated)
The sealed isolated evaluation recorded in `docs/test_metrics.json` (`generated_at_utc: 2026-11-28T07:40:22Z`, `overall_pass: true`) used:
1. **MIMIC-IV Clinical Database Demo v2.2** (PhysioNet Open Access, **ODbL v1.0**):
   - Official URL: `https://physionet.org/content/mimic-iv-demo/2.2/`
   - Tables used: `patients.csv.gz` (`100` rows), `admissions.csv.gz` (`275` rows), `diagnoses_icd.csv.gz` (`4,506` rows; `123` ICD-10 admissions), `procedures_icd.csv.gz` (`722` rows), `drgcodes.csv.gz` (`454` rows; `99` comparable ICD-10 + `HCFA` MS-DRG stays).
   - Outcome: `123/123` (`100.0%`) upstream MS-DRG parity, `80/99` exact HCFA DRG matches (`86/99` same MDC), `25` severity-driver cases, cohort CMI `3.3043`.
2. **CMS Medicare Inpatient Hospitals — by Geography and Service** (Centers for Medicare & Medicaid Services, **Public Domain**):
   - Official Portal: `https://data.cms.gov/provider-summary-by-type-of-service/medicare-inpatient-hospitals/medicare-inpatient-hospitals-by-geography-and-service`
   - API Endpoint: `https://data.cms.gov/data-api/v1/dataset/0a011f40-7063-4c83-bc05-529f3522b727/data`
   - File: `cms_inpatient_drg_geo.csv` (`26,571` rows = `767` National + `25,804` State across `52` geos), ingested into SQLite WAL in `294.165 ms`.

The national mean weighted by discharge counts was USD 18,728.28; the calculation uses the national rows and excludes the bundled demo reference rows. This dataset contains historical payments and lacks the Table 5 RW, GMLOS and AMLOS fields.

## 3. Running Smoke vs Full Evaluation
```powershell
# Smoke run on committed fixtures only
python benchmarks/run_isolated_eval.py --sample-only --output docs/sample_smoke_metrics.json

# Full 3-tier evaluation against external sealed dataset directory
$env:MED_SEALED_BENCHMARK_DIR = "<external_dataset_root>"
python benchmarks/run_isolated_eval.py --output docs/test_metrics.json
```
