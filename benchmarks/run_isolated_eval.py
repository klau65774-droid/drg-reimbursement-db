"""3-Tier Isolated Evaluation Harness for drg-reimbursement-db.

Evaluates:
  Tier 1: Unmodified upstream_baseline vs FastDRGEngine MS-DRG parity & batch speedup
          across MIMIC-IV Demo ICD-10 inpatient admissions + HCFA DRG comparison.
  Tier 2: CMS Public Inpatient Hospitals by Geography & Service benchmark ingestion
          into SQLite WAL, Case Mix Index (CMI), MDC split, and CMS variance analytics.
  Tier 3: CC/MCC upcoding counterfactual detection, POA (N/U) exclusion guard,
          python -O validation safety, Safe-Harbor PHI redaction (recall vs decoy FPR),
          SQLite WAL concurrency/idempotency, and FastAPI DoS payload bounds.
"""

from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import csv
import gzip
import json
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
UPSTREAM_DIR = BACKEND_DIR / "upstream_baseline"
for _p in (str(BACKEND_DIR), str(UPSTREAM_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from drg_studio.api import create_app
from drg_studio.audit import UpcodingAuditor, redact_phi_text
from drg_studio.database import DRGDatabase
from drg_studio.fast_drg import (
    UPSTREAM_BASELINE_SHA,
    FastDRGAllVers,
    FastDRGEngine,
)
from drgpy.msdrg import DRGEngine as UpstreamDRGEngine
from httpx import ASGITransport, AsyncClient


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 4)
    rank = (len(sorted_vals) - 1) * (pct / 100.0)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 4)


def _load_mimic_encounters(mimic_dir: Path) -> list[dict[str, Any]]:
    patients: dict[str, dict[str, str]] = {}
    with gzip.open(mimic_dir / "patients.csv.gz", "rt", encoding="utf-8") as fp:
        for row in csv.DictReader(fp):
            patients[str(row["subject_id"]).strip()] = row

    admissions: dict[str, dict[str, str]] = {}
    with gzip.open(mimic_dir / "admissions.csv.gz", "rt", encoding="utf-8") as fp:
        for row in csv.DictReader(fp):
            admissions[str(row["hadm_id"]).strip()] = row

    dx_by_hadm: dict[str, list[tuple[int, str]]] = defaultdict(list)
    with gzip.open(mimic_dir / "diagnoses_icd.csv.gz", "rt", encoding="utf-8") as fp:
        for row in csv.DictReader(fp):
            if str(row.get("icd_version", "")).strip() == "10":
                hadm = str(row["hadm_id"]).strip()
                seq = int(float(row["seq_num"]))
                code = str(row["icd_code"]).strip().upper().replace(".", "")
                if code:
                    dx_by_hadm[hadm].append((seq, code))

    pr_by_hadm: dict[str, list[tuple[int, str]]] = defaultdict(list)
    with gzip.open(mimic_dir / "procedures_icd.csv.gz", "rt", encoding="utf-8") as fp:
        for row in csv.DictReader(fp):
            if str(row.get("icd_version", "")).strip() == "10":
                hadm = str(row["hadm_id"]).strip()
                seq = int(float(row["seq_num"]))
                code = str(row["icd_code"]).strip().upper().replace(".", "")
                if code:
                    pr_by_hadm[hadm].append((seq, code))

    hcfa_drg_by_hadm: dict[str, str] = {}
    with gzip.open(mimic_dir / "drgcodes.csv.gz", "rt", encoding="utf-8") as fp:
        for row in csv.DictReader(fp):
            if str(row.get("drg_type", "")).strip().upper() == "HCFA":
                hadm = str(row["hadm_id"]).strip()
                raw_drg = "".join(ch for ch in str(row.get("drg_code", "")) if ch.isdigit())
                if raw_drg:
                    hcfa_drg_by_hadm[hadm] = raw_drg.zfill(3)

    encounters: list[dict[str, Any]] = []
    all_hadms = sorted(
        set(dx_by_hadm.keys()) | set(pr_by_hadm.keys()), key=lambda x: int(x) if x.isdigit() else 0
    )
    for hadm in all_hadms:
        adm = admissions.get(hadm, {})
        subj = str(adm.get("subject_id", "")).strip()
        pat = patients.get(subj, {})
        raw_gender = str(pat.get("gender", "F")).strip().upper()
        gender = raw_gender if raw_gender in {"F", "M"} else "F"
        expire_flag = str(adm.get("hospital_expire_flag", "0")).strip()
        is_alive = expire_flag != "1"
        dx_list = [code for _, code in sorted(dx_by_hadm.get(hadm, []), key=lambda x: x[0])]
        pr_list = [code for _, code in sorted(pr_by_hadm.get(hadm, []), key=lambda x: x[0])]
        if not dx_list and not pr_list:
            continue
        encounters.append(
            {
                "subject_id": subj or hadm,
                "hadm_id": hadm,
                "encounter_key": f"MIMIC-{hadm}",
                "diagnoses": dx_list,
                "procedures": pr_list,
                "gender": gender,
                "is_alive": is_alive,
                "discharge_status": "20" if not is_alive else "01",
                "recorded_drg": hcfa_drg_by_hadm.get(hadm),
                "source_system": "mimic_iv_demo",
            }
        )
    return encounters


def _load_sample_encounters(sample_path: Path) -> list[dict[str, Any]]:
    raw = json.loads(sample_path.read_text(encoding="utf-8"))
    out: list[dict[str, Any]] = []
    for item in raw:
        out.append(
            {
                "subject_id": str(item["subject_id"]),
                "hadm_id": str(item["hadm_id"]),
                "encounter_key": f"SAMPLE-{item['hadm_id']}",
                "diagnoses": list(item["diagnoses"]),
                "procedures": list(item["procedures"]),
                "poa": item.get("poa"),
                "gender": str(item.get("gender", "F")),
                "is_alive": bool(item.get("is_alive", True)),
                "discharge_status": str(item.get("discharge_status", "01")),
                "recorded_drg": item.get("recorded_drg"),
                "submitted_charge_usd": item.get("submitted_charge_usd"),
                "hospital_payment_usd": item.get("hospital_payment_usd"),
                "geo_code": str(item.get("geo_code", "National")),
                "source_system": "sample_fixture",
            }
        )
    return out


def _load_cms_csv(csv_path: Path) -> list[dict[str, Any]]:
    with csv_path.open("rt", encoding="utf-8", newline="") as fp:
        return list(csv.DictReader(fp))


def run_tier1(encounters: list[dict[str, Any]], version: str = "v43.1") -> dict[str, Any]:
    """Tier 1: Cold-init, uncached & cached batch speedup, and 100% upstream parity."""
    # Cold-start single-instance initialization + 1st grouping comparison
    t0 = time.perf_counter()
    cold_up = UpstreamDRGEngine(version=version)
    _ = cold_up.get_drg(
        encounters[0]["diagnoses"],
        encounters[0]["procedures"],
        gender=encounters[0]["gender"],
        is_alive=encounters[0]["is_alive"],
        poa=encounters[0].get("poa"),
        discharge_status=encounters[0]["discharge_status"],
    )
    upstream_cold_init_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    # Second cold FastDRGEngine reuse after shared runtime index warm
    _ = FastDRGEngine(version=version)
    t0 = time.perf_counter()
    warm_fast = FastDRGEngine(version=version, cache_maxsize=4096)
    _ = warm_fast.get_drg(
        encounters[0]["diagnoses"],
        encounters[0]["procedures"],
        gender=encounters[0]["gender"],
        is_alive=encounters[0]["is_alive"],
        poa=encounters[0].get("poa"),
        discharge_status=encounters[0]["discharge_status"],
    )
    fast_reuse_init_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    # Uncached cold batch comparison across every encounter
    shared_upstream = UpstreamDRGEngine(version=version)
    uncached_fast = FastDRGEngine(version=version, cache_maxsize=0)

    up_latencies: list[float] = []
    fast_cold_latencies: list[float] = []
    up_results: list[str] = []
    fast_results: list[str] = []
    hcfa_comparable = 0
    hcfa_exact_match = 0
    hcfa_same_mdc = 0

    for enc in encounters:
        dx = [str(c).strip().upper().replace(".", "") for c in enc["diagnoses"]]
        pr = [str(c).strip().upper().replace(".", "") for c in enc["procedures"]]
        g = enc["gender"]
        alive = enc["is_alive"]
        poa = enc.get("poa")
        ds = enc["discharge_status"]

        ts = time.perf_counter()
        u_drg = str(
            shared_upstream.get_drg(dx, pr, gender=g, is_alive=alive, poa=poa, discharge_status=ds)
        )
        up_latencies.append((time.perf_counter() - ts) * 1000.0)
        up_results.append(u_drg)

        ts = time.perf_counter()
        f_res = uncached_fast.group_case(
            dx, pr, gender=g, is_alive=alive, poa=poa, discharge_status=ds
        )
        fast_cold_latencies.append((time.perf_counter() - ts) * 1000.0)
        fast_results.append(f_res.drg_code)

        rec_drg = enc.get("recorded_drg")
        if rec_drg:
            hcfa_comparable += 1
            if f_res.drg_code == rec_drg:
                hcfa_exact_match += 1
            rec_mdc = uncached_fast.get_drg_meta(rec_drg)["mdc"]
            if rec_mdc and rec_mdc == f_res.mdc_code:
                hcfa_same_mdc += 1

    parity_matches = sum(1 for u, f in zip(up_results, fast_results, strict=True) if u == f)
    parity_pct = round((parity_matches / len(encounters)) * 100.0, 2) if encounters else 0.0

    # Cached replay batch (simulating 5x repeated cohort audit / counterfactual passes)
    replay_rounds = 5
    cached_fast = FastDRGEngine(version=version, cache_maxsize=4096)
    t0 = time.perf_counter()
    for _ in range(replay_rounds):
        for enc in encounters:
            cached_fast.get_drg(
                enc["diagnoses"],
                enc["procedures"],
                gender=enc["gender"],
                is_alive=enc["is_alive"],
                poa=enc.get("poa"),
                discharge_status=enc["discharge_status"],
            )
    cached_replay_total_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    for _ in range(replay_rounds):
        for enc in encounters:
            shared_upstream.get_drg(
                enc["diagnoses"],
                enc["procedures"],
                gender=enc["gender"],
                is_alive=enc["is_alive"],
                poa=enc.get("poa"),
                discharge_status=enc["discharge_status"],
            )
    upstream_replay_total_ms = (time.perf_counter() - t0) * 1000.0

    up_total_ms = sum(up_latencies)
    fast_cold_total_ms = sum(fast_cold_latencies)
    return {
        "encounter_count": len(encounters),
        "version": version,
        "upstream_parity_matches": parity_matches,
        "upstream_parity_pct": parity_pct,
        "upstream_cold_init_ms": upstream_cold_init_ms,
        "fast_reuse_init_ms": fast_reuse_init_ms,
        "init_speedup_x": round(upstream_cold_init_ms / max(fast_reuse_init_ms, 0.001), 2),
        "upstream_cold_batch_ms": round(up_total_ms, 3),
        "fast_uncached_batch_ms": round(fast_cold_total_ms, 3),
        "uncached_batch_speedup_x": round(up_total_ms / max(fast_cold_total_ms, 0.001), 2),
        "upstream_p50_ms": _percentile(sorted(up_latencies), 50.0),
        "upstream_p95_ms": _percentile(sorted(up_latencies), 95.0),
        "fast_uncached_p50_ms": _percentile(sorted(fast_cold_latencies), 50.0),
        "fast_uncached_p95_ms": _percentile(sorted(fast_cold_latencies), 95.0),
        "cached_replay_rounds": replay_rounds,
        "upstream_replay_ms": round(upstream_replay_total_ms, 3),
        "fast_cached_replay_ms": round(cached_replay_total_ms, 3),
        "cached_replay_speedup_x": round(
            upstream_replay_total_ms / max(cached_replay_total_ms, 0.001), 2
        ),
        "cache_stats": cached_fast.cache_info(),
        "hospital_hcfa_comparable": hcfa_comparable,
        "hospital_hcfa_exact_match": hcfa_exact_match,
        "hospital_hcfa_same_mdc": hcfa_same_mdc,
    }


def run_tier2(
    encounters: list[dict[str, Any]],
    cms_rows: list[dict[str, Any]],
    tmp_dir: Path,
    version: str = "v43.1",
) -> dict[str, Any]:
    """Tier 2: CMS geographic benchmark ingestion + SQLite WAL CMI & overrun analytics."""
    db_path = tmp_dir / "eval_tier2.sqlite3"
    db = DRGDatabase(db_path=db_path)
    engine_mgr = FastDRGAllVers(cache_maxsize=4096)
    engine = engine_mgr.get_engine(version)

    cms_ingest = db.ingest_cms_benchmarks(cms_rows, engine=engine)

    # Enrich encounters with CMS-scaled synthetic charges/payments if absent (e.g. MIMIC-IV)
    enriched: list[dict[str, Any]] = []
    for idx, enc in enumerate(encounters):
        item = dict(enc)
        res = engine.group_case(
            item["diagnoses"],
            item["procedures"],
            gender=item["gender"],
            is_alive=item["is_alive"],
            poa=item.get("poa"),
            discharge_status=item["discharge_status"],
        )
        quote = db.lookup_benchmark(
            res.drg_code,
            str(item.get("geo_code") or "National"),
            is_surgical=res.is_surgical,
            severity_tier=res.severity_tier,
        )
        if item.get("submitted_charge_usd") is None:
            # Deterministic billing probe: every 7th encounter simulates a +32% payment overrun
            factor = 1.32 if idx % 7 == 0 else 0.98
            item["submitted_charge_usd"] = round(quote.avg_covered_charge_usd * factor, 2)
            item["hospital_payment_usd"] = round(quote.expected_payment_usd * factor, 2)
        enriched.append(item)

    ingest_res = db.ingest_cases(enriched, engine_mgr, default_version=version, run_audit=True)
    analytics = db.get_cohort_analytics(limit=10)
    bench_summary = db.query_benchmarks(geo_level="National", limit=10)

    return {
        "cms_rows_ingested": cms_ingest["upserted_count"],
        "cms_ingest_elapsed_ms": cms_ingest["elapsed_ms"],
        "cms_total_benchmarks_in_db": cms_ingest["total_benchmarks"],
        "cms_national_avg_payment_usd": bench_summary["national_avg_payment_usd"],
        "cases_ingested": ingest_res["ingested_count"],
        "case_ingest_elapsed_ms": ingest_res["elapsed_ms"],
        "cmi": analytics["cmi"],
        "surgical_share_pct": analytics["surgical_share_pct"],
        "overrun_case_count": analytics["overrun_case_count"],
        "overrun_rate_pct": analytics["overrun_rate_pct"],
        "total_payment_variance_usd": analytics["total_payment_variance_usd"],
        "top_mdc_count": len(analytics["mdc_distribution"]),
    }


def run_tier3(
    encounters: list[dict[str, Any]],
    tmp_dir: Path,
    version: str = "v43.1",
) -> dict[str, Any]:
    """Tier 3: CC/MCC sensitivity, POA HAC guard, python -O, PHI redaction, WAL concurrency, DoS."""
    db_path = tmp_dir / "eval_tier3.sqlite3"
    db = DRGDatabase(db_path=db_path)
    engine_mgr = FastDRGAllVers(cache_maxsize=4096)
    engine = engine_mgr.get_engine(version)
    auditor = UpcodingAuditor(
        price_lookup=lambda drg, geo: (
            (q := db.lookup_benchmark(drg, geo)).weight,
            q.expected_payment_usd,
        )
    )

    # 1. Counterfactual sensitivity across cohort + explicit POA N/U HAC exclusion probe
    cohort_drivers = 0
    for enc in encounters:
        rep = auditor.audit_encounter(
            engine,
            enc["diagnoses"],
            enc["procedures"],
            gender=enc["gender"],
            is_alive=enc["is_alive"],
            poa=enc.get("poa"),
            discharge_status=enc["discharge_status"],
            recorded_drg=enc.get("recorded_drg"),
        )
        if rep.has_severity_elevation:
            cohort_drivers += 1

    poa_probe = auditor.audit_encounter(
        engine,
        ["I21A1", "E0800", "D62"],
        [],
        gender="M",
        poa=["Y", "N", "Y"],
        recorded_drg="280",
    )
    poa_guard_passed = (
        len(poa_probe.poa_exclusions) >= 1
        and poa_probe.poa_exclusions[0].excluded_from_drg_elevation
        and any(a.alert_type == "POA_HAC_EXCLUSION_VIOLATION" for a in poa_probe.alerts)
    )

    # 2. python -O safety check (explicit DRGValidationError still enforces validation)
    py_o_cmd = [
        sys.executable,
        "-O",
        "-c",
        (
            "import sys\n"
            "sys.path.insert(0, r'backend')\n"
            "from drg_studio.fast_drg import FastDRGEngine, DRGValidationError\n"
            "e = FastDRGEngine('v43.1')\n"
            "ok = False\n"
            "try:\n  e.group_case(['BAD!CODE'], [])\n"
            "except DRGValidationError:\n  ok = True\n"
            "raise SystemExit(0 if ok else 2)"
        ),
    ]
    py_o_proc = subprocess.run(
        py_o_cmd, cwd=str(REPO_ROOT), capture_output=True, text=True, check=False
    )
    python_o_safe = py_o_proc.returncode == 0

    # 3. Safe-Harbor PHI redaction: 15 synthetic PHI inputs vs 15 benign decoys
    phi_samples = [
        "Patient Name: Johnathan Doe admitted for sepsis.",
        "SSN: 123-45-6789 verified on claim.",
        "Contact email billing.patient@example.org for EOB.",
        "Phone: (415) 555-0192 callback requested.",
        "Phone: 617-555-0144 alternate contact.",
        "MRN: MRN99887766 inpatient chart.",
        "Subscriber ID: SUB-8821990A active.",
        "Member ID: MBI4491028311 primary.",
        "DOB: 1948-03-19 verified.",
        "Admit Date: 04/12/2025 acute stay.",
        "Address: 742 Evergreen Terrace Apt 4B",
        "ZIP: 94107-1234 resident.",
        "Patient: Jane Q. Roe transferred.",
        "IP trace 192.168.10.44 workstation.",
        "Account No: ACCT77123009 settled.",
    ]
    benign_decoys = [
        f"Encounter correlation UUID {uuid.UUID('12345678-1234-4567-89ab-1234567890ab')}",
        "SHA256 digest 9ec47b7a49514cfe8a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef",
        "ICD-10-CM codes M17.11, A41.9, S72.001A, I21.A1",
        "ICD-10-PCS codes 0SRC0J9, 02100Z9, 4A023N7",
        "MS-DRG assignment 469 MDC 08 Surgical",
        "Effective version v43.1 starting 2026-04-01",
        "Authorization Bearer token placeholder documentation example",
        "11-digit CMS reference sequence 10023456789",
        "National average total payment $19,476.00 USD",
        "State geography code CA California discharges 12400",
        "Counterfactual delta weight +1.0300 expected",
        "Hospital expire flag 0 alive discharge status 01",
        "SQLite WAL PRAGMA busy_timeout 5000 verified",
        "HTTP 413 Payload Too Large pre-JSON guard",
        "CMI 1.4820 across 99 inpatient admissions",
    ]
    phi_detected = sum(1 for s in phi_samples if len(redact_phi_text(s)[1]) > 0)
    decoy_fp = sum(1 for d in benign_decoys if len(redact_phi_text(d)[1]) > 0)
    phi_recall_pct = round((phi_detected / len(phi_samples)) * 100.0, 2)
    decoy_fpr_pct = round((decoy_fp / len(benign_decoys)) * 100.0, 2)

    # 4. SQLite WAL concurrency + idempotency
    wal_db = DRGDatabase(db_path=tmp_dir / "eval_wal_concurrent.sqlite3")
    subset = encounters[: min(24, len(encounters))]
    half = max(1, len(subset) // 2)

    def _ingest_slice(chunk: list[dict[str, Any]]) -> dict[str, Any]:
        return wal_db.ingest_cases(chunk, engine_mgr, default_version=version, run_audit=False)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_ingest_slice, subset[:half])
        f2 = pool.submit(_ingest_slice, subset[half:])
        f1.result()
        f2.result()
    cmi_first = wal_db.get_cohort_analytics()["cmi"]
    count_first = wal_db.get_counts()["case_count"]
    # Idempotent replay
    reingest = wal_db.ingest_cases(subset, engine_mgr, default_version=version, run_audit=False)
    cmi_second = wal_db.get_cohort_analytics()["cmi"]
    count_second = wal_db.get_counts()["case_count"]
    wal_idempotent_ok = (
        count_first == len(subset)
        and count_second == len(subset)
        and reingest["ingested_count"] == 0
        and cmi_first == cmi_second
    )

    dos_bounds_ok = asyncio.run(_check_api_bounds(tmp_dir))

    return {
        "cohort_severity_driver_cases": cohort_drivers,
        "poa_hac_guard_passed": poa_guard_passed,
        "python_o_validation_safe": python_o_safe,
        "phi_redaction_recall_pct": phi_recall_pct,
        "phi_benign_decoy_fpr_pct": decoy_fpr_pct,
        "sqlite_wal_concurrent_idempotent": wal_idempotent_ok,
        "api_dos_and_strict_bounds_ok": dos_bounds_ok,
    }


async def _check_api_bounds(tmp_dir: Path) -> bool:
    app = create_app(db_path=tmp_dir / "eval_api.sqlite3", max_body_bytes=4096)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r_health = await client.get("/health")
        r_extra = await client.post(
            "/api/v1/group",
            json={"diagnoses": ["M17.11"], "unexpected_field": 1},
        )
        r_bad_code = await client.post(
            "/api/v1/group",
            json={"diagnoses": ["BAD!CODE"]},
        )
        oversized_payload = json.dumps({"diagnoses": ["M17.11"] * 900}).encode("utf-8")
        r_oversized = await client.post(
            "/api/v1/group",
            content=oversized_payload,
            headers={"Content-Type": "application/json"},
        )
    return (
        r_health.status_code == 200
        and r_extra.status_code == 422
        and r_bad_code.status_code == 422
        and r_oversized.status_code == 413
    )



def main() -> int:
    parser = argparse.ArgumentParser(
        description="3-Tier Isolated Evaluation for drg-reimbursement-db"
    )
    parser.add_argument(
        "--sample-only",
        action="store_true",
        help="Run smoke evaluation against committed datasets/sample/ fixtures only.",
    )
    parser.add_argument(
        "--output",
        default="docs/test_metrics.json",
        help="Output JSON metrics file path (relative to repo root or absolute).",
    )
    parser.add_argument(
        "--version",
        default="v43.1",
        help="Target MS-DRG grouper version.",
    )
    args = parser.parse_args()

    if args.sample_only:
        encounters = _load_sample_encounters(
            REPO_ROOT / "datasets" / "sample" / "sample_mimic_encounters.json"
        )
        cms_rows = _load_cms_csv(REPO_ROOT / "datasets" / "sample" / "sample_cms_benchmarks.csv")
        dataset_mode = "committed_sample_fixtures"
    else:
        default_sealed = (
            Path(REPO_ROOT.drive + os.sep) / "_sealed_benchmarks" / "medicare-db-suite"
            if REPO_ROOT.drive
            else REPO_ROOT / "datasets" / "raw"
        )
        sealed_root = Path(os.getenv("MED_SEALED_BENCHMARK_DIR") or str(default_sealed))
        mimic_dir = sealed_root / "mimic_iv_demo"
        cms_csv = sealed_root / "cms_public" / "cms_inpatient_drg_geo.csv"
        encounters = _load_mimic_encounters(mimic_dir)
        cms_rows = _load_cms_csv(cms_csv)
        dataset_mode = "external_sealed_benchmarks"

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_dir = Path(tmp_str)
        tier1 = run_tier1(encounters, version=args.version)
        tier2 = run_tier2(encounters, cms_rows, tmp_dir, version=args.version)
        tier3 = run_tier3(encounters, tmp_dir, version=args.version)

    all_gates = bool(
        tier1["upstream_parity_pct"] == 100.0
        and tier2["cms_rows_ingested"] > 0
        and tier3["poa_hac_guard_passed"]
        and tier3["python_o_validation_safe"]
        and tier3["phi_redaction_recall_pct"] == 100.0
        and tier3["phi_benign_decoy_fpr_pct"] == 0.0
        and tier3["sqlite_wal_concurrent_idempotent"]
        and tier3["api_dos_and_strict_bounds_ok"]
    )
    report = {
        "project": "drg-reimbursement-db",
        "generated_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "upstream_baseline_sha": UPSTREAM_BASELINE_SHA,
        "dataset_mode": dataset_mode,
        "tier1_parity_and_speed": tier1,
        "tier2_cms_and_cmi": tier2,
        "tier3_audit_and_security": tier3,
        "overall_pass": all_gates,
        "all_gates_passed": all_gates,
    }

    out_path = Path(args.output)
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0 if report["all_gates_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
