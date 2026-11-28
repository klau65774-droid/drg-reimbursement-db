"""SQLite WAL database, CMI analytics, CC/MCC sensitivity, and Safe-Harbor PHI tests."""

from __future__ import annotations

import concurrent.futures
import csv
import json
from pathlib import Path

from drg_studio.audit import UpcodingAuditor, redact_phi_record, redact_phi_text
from drg_studio.database import DRGDatabase
from drg_studio.fast_drg import FastDRGAllVers, FastDRGEngine

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_sqlite_wal_idempotency_and_cms_benchmarks(tmp_path: Path) -> None:
    db_path = tmp_path / "test_wal.sqlite3"
    db = DRGDatabase(db_path=db_path)
    with db._session() as conn:
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert str(mode).lower() == "wal"

    mgr = FastDRGAllVers()
    engine = mgr.get_engine("v43.1")

    with (REPO_ROOT / "datasets" / "sample" / "sample_cms_benchmarks.csv").open(
        "rt", encoding="utf-8", newline=""
    ) as fp:
        cms_rows = list(csv.DictReader(fp))
    cms_res = db.ingest_cms_benchmarks(cms_rows, engine=engine)
    assert cms_res["upserted_count"] == len(cms_rows)

    sample_cases = json.loads(
        (REPO_ROOT / "datasets" / "sample" / "sample_mimic_encounters.json").read_text(
            encoding="utf-8"
        )
    )
    payload = [
        {**c, "encounter_key": f"ENC-{c['hadm_id']}", "patient_ref": c["subject_id"]}
        for c in sample_cases
    ]
    res1 = db.ingest_cases(payload, mgr, run_audit=True)
    assert res1["ingested_count"] == len(payload)
    assert res1["updated_count"] == 0
    assert res1["cmi"] > 1.5

    # Idempotent replay must update in-place without duplicating cases or drifting CMI
    res2 = db.ingest_cases(payload, mgr, run_audit=True)
    assert res2["ingested_count"] == 0
    assert res2["updated_count"] == len(payload)
    assert res2["total_cases_in_db"] == len(payload)
    assert res2["cmi"] == res1["cmi"]

    analytics = db.get_cohort_analytics()
    assert analytics["total_cases"] == len(payload)
    assert analytics["surgical_cases"] + analytics["medical_cases"] == len(payload)
    assert analytics["overrun_case_count"] >= 1

    bench_ca = db.query_benchmarks(geo_level="State", geo_code="CA")
    assert bench_ca["total_rows"] >= 2


def test_concurrent_sqlite_wal_ingestion(tmp_path: Path) -> None:
    db = DRGDatabase(db_path=tmp_path / "concurrent.sqlite3")
    mgr = FastDRGAllVers()
    cases = [
        {
            "encounter_key": f"CONC-{i}",
            "patient_ref": f"PAT-{i}",
            "diagnoses": ["M17.11", "A41.9"] if i % 2 == 0 else ["I48.20"],
            "procedures": ["0SRC0J9"] if i % 2 == 0 else [],
            "gender": "F",
        }
        for i in range(20)
    ]

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(db.ingest_cases, cases[i : i + 5], mgr, run_audit=False)
            for i in range(0, 20, 5)
        ]
        for f in futs:
            f.result()

    assert db.get_counts()["case_count"] == 20


def test_upcoding_counterfactual_and_poa_hac_guard() -> None:
    engine = FastDRGEngine("v43.1")
    auditor = UpcodingAuditor(
        price_lookup=lambda drg, _geo: (
            (2.94, 19476.0)
            if drg == "469"
            else ((1.91, 12652.8) if drg == "470" else (1.64, 10864.2))
        )
    )

    rep_mcc = auditor.audit_encounter(
        engine,
        ["M17.11", "A41.9", "I10"],
        ["0SRC0J9"],
        poa=["Y", "Y", "Y"],
        gender="F",
    )
    assert rep_mcc.baseline_result.drg_code == "469"
    assert rep_mcc.has_severity_elevation is True
    assert rep_mcc.drivers[0].icd_code == "A419"
    assert rep_mcc.drivers[0].counterfactual_drg == "470"
    assert rep_mcc.max_delta_payment_usd > 6000.0

    # POA='N' HAC exclusion check
    rep_poa = auditor.audit_encounter(
        engine,
        ["I21.A1", "E08.00", "D62"],
        [],
        poa=["Y", "N", "Y"],
        gender="M",
        recorded_drg="280",
    )
    assert rep_poa.baseline_result.drg_code == "281"
    assert len(rep_poa.poa_exclusions) == 1
    assert rep_poa.poa_exclusions[0].icd_code == "E0800"
    assert rep_poa.poa_exclusions[0].would_elevate_if_poa_y is True
    assert any(a.alert_type == "POA_HAC_EXCLUSION_VIOLATION" for a in rep_poa.alerts)


def test_safe_harbor_phi_redaction_recall_and_zero_decoy_fpr() -> None:
    phi_texts = [
        "Patient Name: Alice Mercer",
        "SSN: 987-65-4321",
        "Email: alice.mercer@example.com",
        "Phone: (212) 555-0188",
        "MRN: MRN55443322",
        "DOB: 1951-07-04",
        "Address: 100 Main Street",
        "ZIP: 10001-4421",
    ]
    for txt in phi_texts:
        redacted, cats = redact_phi_text(txt)
        assert len(cats) >= 1, f"Missed PHI in: {txt}"
        assert "[REDACTED" in redacted or "XX" in redacted

    decoys = [
        "UUID 550e8400-e29b-41d4-a716-446655440000",
        "SHA256 e70d7a0388ec55b6de40cdebe46f9d9d15361d70e70d7a0388ec55b6de40cdebe4",
        "ICD-10 S72.001A I21.A1 02HA0RS",
        "MS-DRG 469 MDC 08 Surgical",
        "Effective 2026-04-01 v43.1",
        "Bearer token header format",
        "Order reference 12345678901",
    ]
    for decoy in decoys:
        redacted, cats = redact_phi_text(decoy)
        assert cats == [], f"False positive on decoy {decoy!r}: {cats}"
        assert redacted == decoy

    rec = redact_phi_record(
        {
            "subject_id": 10001,
            "hadm_id": 20001,
            "patient_name": "Jane Doe",
            "anchor_age": 93,
            "admittime": "2025-02-14 08:15:00",
            "zip_code": "02115",
            "drg_code": "469",
        }
    )
    assert rec["patient_token"].startswith("PT-")
    assert rec["hadm_id"].startswith("ENC-")
    assert rec["patient_name"] == "[REDACTED_PATIENT_NAME]"
    assert rec["anchor_age"] == "90+"
    assert rec["admittime"] == "2025"
    assert rec["zip_code"] == "021XX"


def test_national_payment_uses_discharge_weights_and_excludes_seeds(tmp_path: Path) -> None:
    db = DRGDatabase(tmp_path / "national.sqlite3")
    assert db.query_benchmarks()["national_avg_payment_usd"] == 0
    db.ingest_cms_benchmarks(
        [
            {"DRG_Cd": "470", "Tot_Dschrgs": 10, "Avg_Tot_Pymt_Amt": 3000},
            {"DRG_Cd": "469", "Tot_Dschrgs": 30, "Avg_Tot_Pymt_Amt": 9000},
            {
                "DRG_Cd": "469", "Tot_Dschrgs": 30, "Avg_Tot_Pymt_Amt": 1000,
                "Rndrng_Prvdr_Geo_Lvl": "State", "Rndrng_Prvdr_Geo_Cd": "CA",
            },
        ]
    )
    assert db.query_benchmarks(geo_level="State")["national_avg_payment_usd"] == 7500


def test_concurrent_replay_across_database_instances(tmp_path: Path) -> None:
    path = tmp_path / "shared.sqlite3"
    stores = [DRGDatabase(path), DRGDatabase(path)]
    manager = FastDRGAllVers()
    case = {
        "encounter_key": "raw-demo-encounter",
        "diagnoses": ["I21.A1", "E08.00", "D62"],
        "poa": ["Y", "N", "Y"],
        "recorded_drg": "280",
        "hospital_payment_usd": 50_000,
    }
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(
            pool.map(lambda store: store.ingest_cases([case], manager), stores)
        )
    assert first["ingested_count"] + second["ingested_count"] == 1
    assert first["updated_count"] + second["updated_count"] == 1
    sample_id = first["sample_redacted_records"][0]["case_id"]
    assert sample_id.startswith("ENC-")
    assert second["sample_redacted_records"][0]["case_id"] == sample_id
    analytics = stores[0].get_cohort_analytics()
    assert analytics["total_cases"] == 1
    assert analytics["top_overrun_cases"][0]["case_id"] == sample_id
    alerts = stores[0].query_upcoding_alerts()["alerts"]
    assert alerts and all(row["case_id"] == sample_id for row in alerts)
    assert "raw-demo-encounter" not in str(alerts)
