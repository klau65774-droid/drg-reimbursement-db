"""SQLite WAL inpatient reimbursement, CMI analytics, and CMS MS-DRG benchmark database."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from drg_studio.audit import (
    SensitivityReport,
    UpcodingAuditor,
    pseudonymize_identifier,
    redact_phi_text,
)
from drg_studio.fast_drg import (
    MDC_TITLES,
    DRGValidationError,
    FastDRGAllVers,
    FastDRGEngine,
)

DEFAULT_BASE_RATE_USD = 6624.50
MAX_SQLITE_INT = 2**63 - 1

# Built-in demonstration estimates:
# (weight, avg_covered_charge, avg_total_payment, avg_medicare_payment, is_surgical, mdc, desc)
SEED_CMS_BENCHMARKS: dict[str, tuple[float, float, float, float, int, str, str]] = {
    "001": (
        27.4500,
        742000.0,
        181842.5,
        168500.0,
        1,
        "",
        "Heart Transplant or Implant of Heart Assist System with MCC",
    ),
    "003": (
        19.3500,
        498000.0,
        128184.0,
        118400.0,
        1,
        "",
        "ECMO or Tracheostomy with MV >96 Hours or Principal Diagnosis "
        "Except Face, Mouth and Neck with Major O.R. Procedures",
    ),
    "025": (
        4.5400,
        129500.0,
        30075.2,
        26840.0,
        1,
        "01",
        "Craniotomy and Endovascular Intracranial Procedures with MCC",
    ),
    "026": (
        3.1100,
        89200.0,
        20602.2,
        18100.0,
        1,
        "01",
        "Craniotomy and Endovascular Intracranial Procedures with CC",
    ),
    "027": (
        2.4500,
        71800.0,
        16230.0,
        14120.0,
        1,
        "01",
        "Craniotomy and Endovascular Intracranial Procedures without CC/MCC",
    ),
    "163": (4.8100, 134800.0, 31863.8, 28900.0, 1, "04", "Major Chest Procedures with MCC"),
    "164": (2.6500, 78400.0, 17554.9, 15400.0, 1, "04", "Major Chest Procedures with CC"),
    "165": (1.8900, 56900.0, 12520.3, 10820.0, 1, "04", "Major Chest Procedures without CC/MCC"),
    "175": (
        1.4200,
        41200.0,
        9406.8,
        8210.0,
        0,
        "04",
        "Pulmonary Embolism with MCC or Acute Cor Pulmonale",
    ),
    "176": (0.8800, 26900.0, 5829.6, 4950.0, 0, "04", "Pulmonary Embolism without MCC"),
    "189": (1.2200, 35600.0, 8081.9, 7120.0, 0, "04", "Pulmonary Edema and Respiratory Failure"),
    "190": (
        1.1600,
        33400.0,
        7684.4,
        6780.0,
        0,
        "04",
        "Chronic Obstructive Pulmonary Disease with MCC",
    ),
    "193": (1.3200, 36900.0, 8744.3, 7640.0, 0, "04", "Simple Pneumonia and Pleurisy with MCC"),
    "194": (0.8900, 26100.0, 5895.8, 5020.0, 0, "04", "Simple Pneumonia and Pleurisy with CC"),
    "208": (
        2.6100,
        76200.0,
        17289.9,
        15400.0,
        0,
        "04",
        "Respiratory System Diagnosis with Ventilator Support <=96 Hours",
    ),
    "233": (
        7.2200,
        214500.0,
        47828.9,
        43100.0,
        1,
        "05",
        "Coronary Bypass with Cardiac Catheterization or Open Ablation with MCC",
    ),
    "234": (
        4.8500,
        146800.0,
        32128.8,
        28600.0,
        1,
        "05",
        "Coronary Bypass with Cardiac Catheterization or Open Ablation without MCC",
    ),
    "243": (
        2.5400,
        84500.0,
        16826.2,
        14950.0,
        1,
        "05",
        "Permanent Cardiac Pacemaker Implant with CC",
    ),
    "247": (
        2.1100,
        78200.0,
        13977.7,
        12100.0,
        1,
        "05",
        "Percutaneous Cardiovascular Procedures with Drug-Eluting Stent without MCC",
    ),
    "280": (
        1.6400,
        51400.0,
        10864.2,
        9540.0,
        0,
        "05",
        "Acute Myocardial Infarction, Discharged Alive with MCC",
    ),
    "286": (
        2.1800,
        68400.0,
        14441.4,
        12640.0,
        0,
        "05",
        "Circulatory Disorders Except AMI, with Cardiac Catheterization with MCC",
    ),
    "287": (
        1.1900,
        42100.0,
        7883.2,
        6690.0,
        0,
        "05",
        "Circulatory Disorders Except AMI, with Cardiac Catheterization without MCC",
    ),
    "291": (1.3300, 38900.0, 8810.6, 7890.0, 0, "05", "Heart Failure and Shock with MCC"),
    "292": (0.9100, 27400.0, 6028.3, 5240.0, 0, "05", "Heart Failure and Shock with CC"),
    "293": (0.6600, 20800.0, 4372.2, 3720.0, 0, "05", "Heart Failure and Shock without CC/MCC"),
    "330": (
        2.6000,
        75400.0,
        17223.7,
        15100.0,
        1,
        "06",
        "Major Small and Large Bowel Procedures with CC",
    ),
    "377": (1.7900, 52100.0, 11857.9, 10450.0, 0, "06", "Gastrointestinal Hemorrhage with MCC"),
    "378": (1.0300, 31400.0, 6823.2, 5920.0, 0, "06", "Gastrointestinal Hemorrhage with CC"),
    "392": (
        0.7800,
        24900.0,
        5167.1,
        4350.0,
        0,
        "06",
        "Esophagitis, Gastroenteritis and Miscellaneous Digestive Disorders without MCC",
    ),
    "418": (
        1.7700,
        54800.0,
        11725.4,
        10200.0,
        1,
        "07",
        "Laparoscopic Cholecystectomy without C.D.E. with CC",
    ),
    "460": (
        3.8200,
        128400.0,
        25305.6,
        22400.0,
        1,
        "08",
        "Spinal Fusion Except Cervical without MCC",
    ),
    "469": (
        2.9400,
        89500.0,
        19476.0,
        17120.0,
        1,
        "08",
        "Major Hip and Knee Joint Replacement or Reattachment of Lower Extremity "
        "with MCC or Total Ankle Replacement",
    ),
    "470": (
        1.9100,
        61200.0,
        12652.8,
        10950.0,
        1,
        "08",
        "Major Hip and Knee Joint Replacement or Reattachment of Lower Extremity without MCC",
    ),
    "471": (4.6800, 141200.0, 31002.7, 27650.0, 1, "08", "Cervical Spinal Fusion with MCC"),
    "472": (2.9800, 94600.0, 19741.0, 17320.0, 1, "08", "Cervical Spinal Fusion with CC"),
    "473": (2.3600, 76900.0, 15633.8, 13450.0, 1, "08", "Cervical Spinal Fusion without CC/MCC"),
    "480": (
        2.9100,
        88400.0,
        19277.3,
        17050.0,
        1,
        "08",
        "Hip and Femur Procedures Except Major Joint with MCC",
    ),
    "481": (
        1.9900,
        61900.0,
        13182.8,
        11490.0,
        1,
        "08",
        "Hip and Femur Procedures Except Major Joint with CC",
    ),
    "482": (
        1.5400,
        48700.0,
        10201.7,
        8720.0,
        1,
        "08",
        "Hip and Femur Procedures Except Major Joint without CC/MCC",
    ),
    "521": (
        3.1500,
        95100.0,
        20867.2,
        18500.0,
        1,
        "08",
        "Hip Replacement with Principal Diagnosis of Hip Fracture with MCC",
    ),
    "522": (
        2.2100,
        68200.0,
        14640.1,
        12800.0,
        1,
        "08",
        "Hip Replacement with Principal Diagnosis of Hip Fracture without MCC",
    ),
    "603": (0.8600, 25300.0, 5697.1, 4880.0, 0, "09", "Cellulitis without MCC"),
    "682": (1.4800, 43900.0, 9804.3, 8620.0, 0, "11", "Renal Failure with MCC"),
    "683": (0.9000, 27800.0, 5962.1, 5120.0, 0, "11", "Renal Failure with CC"),
    "698": (
        1.6200,
        47600.0,
        10731.7,
        9410.0,
        0,
        "11",
        "Other Kidney and Urinary Tract Diagnoses with MCC",
    ),
    "699": (
        1.0400,
        31200.0,
        6889.5,
        5940.0,
        0,
        "11",
        "Other Kidney and Urinary Tract Diagnoses with CC",
    ),
    "700": (
        0.7700,
        23900.0,
        5100.9,
        4320.0,
        0,
        "11",
        "Other Kidney and Urinary Tract Diagnoses without CC/MCC",
    ),
    "853": (
        4.9500,
        146200.0,
        32791.3,
        29450.0,
        1,
        "18",
        "Infectious and Parasitic Diseases with O.R. Procedures with MCC",
    ),
    "854": (
        2.2300,
        65800.0,
        14772.6,
        12950.0,
        1,
        "18",
        "Infectious and Parasitic Diseases with O.R. Procedures with CC",
    ),
    "870": (
        6.3200,
        182400.0,
        41866.8,
        37800.0,
        0,
        "18",
        "Septicemia or Severe Sepsis with MV >96 Hours",
    ),
    "871": (
        1.9400,
        56800.0,
        12851.5,
        11420.0,
        0,
        "18",
        "Septicemia or Severe Sepsis without MV >96 Hours with MCC",
    ),
    "872": (
        1.0700,
        32100.0,
        7088.2,
        6120.0,
        0,
        "18",
        "Septicemia or Severe Sepsis without MV >96 Hours without MCC",
    ),
    "919": (1.7600, 53200.0, 11659.1, 10240.0, 0, "21", "Complications of Treatment with MCC"),
    "957": (
        7.0500,
        212000.0,
        46702.7,
        41200.0,
        1,
        "24",
        "Other O.R. Procedures for Multiple Significant Trauma with MCC",
    ),
    "958": (
        4.1200,
        126400.0,
        27292.9,
        23800.0,
        1,
        "24",
        "Other O.R. Procedures for Multiple Significant Trauma with CC",
    ),
    "959": (
        2.6800,
        84100.0,
        17753.7,
        15200.0,
        1,
        "24",
        "Other O.R. Procedures for Multiple Significant Trauma without CC/MCC",
    ),
    "963": (
        2.9600,
        91200.0,
        19608.5,
        17150.0,
        0,
        "24",
        "Other Multiple Significant Trauma with MCC",
    ),
    "964": (1.6500, 51400.0, 10930.4, 9450.0, 0, "24", "Other Multiple Significant Trauma with CC"),
    "965": (
        1.1100,
        35600.0,
        7353.2,
        6280.0,
        0,
        "24",
        "Other Multiple Significant Trauma without CC/MCC",
    ),
    "981": (
        4.6400,
        138900.0,
        30737.7,
        27100.0,
        1,
        "",
        "Extensive O.R. Procedures Unrelated to Principal Diagnosis with MCC",
    ),
    "982": (
        2.6300,
        79600.0,
        17422.4,
        15100.0,
        1,
        "",
        "Extensive O.R. Procedures Unrelated to Principal Diagnosis with CC",
    ),
    "983": (
        1.7900,
        55800.0,
        11857.9,
        10180.0,
        1,
        "",
        "Extensive O.R. Procedures Unrelated to Principal Diagnosis without CC/MCC",
    ),
}


@dataclass(frozen=True, slots=True)
class BenchmarkQuote:
    weight: float
    expected_payment_usd: float
    avg_covered_charge_usd: float
    avg_total_payment_usd: float
    avg_medicare_payment_usd: float
    geo_code: str
    benchmark_source: str


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fallback_weight(drg_code: str, is_surgical: bool, severity_tier: str) -> float:
    if drg_code == "000":
        return 0.0
    if is_surgical:
        return {"MCC": 3.40, "CC": 2.15}.get(severity_tier, 1.55)
    return {"MCC": 1.75, "CC": 1.15}.get(severity_tier, 0.80)


class DRGDatabase:
    """Thread-safe SQLite WAL database for inpatient DRG reimbursement & CMS benchmarks."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        base_rate_usd: float = DEFAULT_BASE_RATE_USD,
    ) -> None:
        raw_path = db_path or os.getenv("DRG_DB_PATH") or "data/drg_reimbursement.sqlite3"
        self.db_path = Path(raw_path)
        self.base_rate_usd = base_rate_usd
        self._write_lock = threading.RLock()
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self.seed_default_benchmarks_if_empty()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    @contextmanager
    def _session(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        with (self._write_lock if write else nullcontext()), closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn

    def _init_schema(self) -> None:
        with self._session(write=True) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS inpatient_cases (
                    case_id TEXT PRIMARY KEY,
                    encounter_key TEXT UNIQUE NOT NULL,
                    patient_token TEXT NOT NULL,
                    service_date TEXT,
                    drg_version TEXT NOT NULL,
                    gender TEXT NOT NULL,
                    is_alive INTEGER NOT NULL,
                    discharge_status TEXT NOT NULL,
                    submitted_charge_usd REAL,
                    hospital_payment_usd REAL,
                    recorded_drg TEXT,
                    geo_code TEXT NOT NULL DEFAULT 'National',
                    source_system TEXT NOT NULL DEFAULT 'api',
                    redacted_notes TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS case_diagnoses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES inpatient_cases(case_id) ON DELETE CASCADE,
                    seq_num INTEGER NOT NULL,
                    icd_code TEXT NOT NULL,
                    raw_code TEXT NOT NULL,
                    poa_flag TEXT NOT NULL,
                    is_principal INTEGER NOT NULL,
                    UNIQUE(case_id, seq_num)
                );

                CREATE TABLE IF NOT EXISTS case_procedures (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    case_id TEXT NOT NULL REFERENCES inpatient_cases(case_id) ON DELETE CASCADE,
                    seq_num INTEGER NOT NULL,
                    icd_code TEXT NOT NULL,
                    raw_code TEXT NOT NULL,
                    UNIQUE(case_id, seq_num)
                );

                CREATE TABLE IF NOT EXISTS drg_assignments (
                    case_id TEXT PRIMARY KEY REFERENCES inpatient_cases(case_id) ON DELETE CASCADE,
                    drg_version TEXT NOT NULL,
                    drg_code TEXT NOT NULL,
                    mdc_code TEXT NOT NULL,
                    drg_title TEXT NOT NULL,
                    is_surgical INTEGER NOT NULL,
                    is_medical INTEGER NOT NULL,
                    severity_tier TEXT NOT NULL,
                    cms_weight REAL NOT NULL,
                    cms_expected_payment_usd REAL NOT NULL,
                    cms_reference_charge_usd REAL NOT NULL,
                    charge_variance_usd REAL,
                    payment_variance_usd REAL,
                    benchmark_source TEXT NOT NULL,
                    upstream_drg_code TEXT,
                    parity_match INTEGER,
                    latency_ms REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS cms_drg_benchmarks (
                    geo_level TEXT NOT NULL,
                    geo_code TEXT NOT NULL,
                    geo_name TEXT NOT NULL,
                    drg_code TEXT NOT NULL,
                    drg_desc TEXT NOT NULL,
                    mdc_code TEXT NOT NULL,
                    is_surgical INTEGER NOT NULL,
                    total_discharges INTEGER NOT NULL,
                    avg_covered_charges REAL NOT NULL,
                    avg_total_payments REAL NOT NULL,
                    avg_medicare_payments REAL NOT NULL,
                    relative_weight REAL NOT NULL,
                    source_name TEXT NOT NULL DEFAULT 'cms_public',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (geo_level, geo_code, drg_code)
                );

                CREATE TABLE IF NOT EXISTS upcoding_alerts (
                    alert_id TEXT PRIMARY KEY,
                    case_id TEXT NOT NULL REFERENCES inpatient_cases(case_id) ON DELETE CASCADE,
                    drg_version TEXT NOT NULL,
                    alert_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    driver_dx TEXT,
                    baseline_drg TEXT NOT NULL,
                    counterfactual_drg TEXT,
                    delta_payment_usd REAL NOT NULL,
                    detail TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_cases_source_ver
                    ON inpatient_cases(source_system, drg_version);
                CREATE INDEX IF NOT EXISTS idx_cases_token
                    ON inpatient_cases(patient_token);
                CREATE INDEX IF NOT EXISTS idx_dx_case_code
                    ON case_diagnoses(case_id, icd_code);
                CREATE INDEX IF NOT EXISTS idx_pr_case_code
                    ON case_procedures(case_id, icd_code);
                CREATE INDEX IF NOT EXISTS idx_assign_drg_mdc
                    ON drg_assignments(drg_code, mdc_code);
                CREATE INDEX IF NOT EXISTS idx_assign_var
                    ON drg_assignments(payment_variance_usd DESC);
                CREATE INDEX IF NOT EXISTS idx_bench_drg_geo
                    ON cms_drg_benchmarks(drg_code, geo_level, geo_code);
                CREATE INDEX IF NOT EXISTS idx_alerts_type_sev
                    ON upcoding_alerts(alert_type, severity, delta_payment_usd DESC);
                """
            )

    def seed_default_benchmarks_if_empty(self) -> int:
        """Seed compact CMS national reference weights when benchmark table is empty."""
        with self._session(write=True) as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM cms_drg_benchmarks").fetchone()
            if row is not None and int(row["cnt"]) > 0:
                return 0
            now = _utc_now_iso()
            records = [
                (
                    "National",
                    "National",
                    "United States",
                    drg_code,
                    desc,
                    mdc,
                    is_surg,
                    1000,
                    avg_chrg,
                    avg_tot,
                    avg_mdcr,
                    weight,
                    "bundled_cms_seed",
                    now,
                )
                for drg_code, (
                    weight,
                    avg_chrg,
                    avg_tot,
                    avg_mdcr,
                    is_surg,
                    mdc,
                    desc,
                ) in SEED_CMS_BENCHMARKS.items()
            ]
            conn.executemany(
                """
                INSERT OR IGNORE INTO cms_drg_benchmarks (
                    geo_level, geo_code, geo_name, drg_code, drg_desc, mdc_code, is_surgical,
                    total_discharges, avg_covered_charges, avg_total_payments,
                    avg_medicare_payments, relative_weight, source_name, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                records,
            )
            return len(records)

    def ingest_cms_benchmarks(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        engine: FastDRGEngine | None = None,
    ) -> dict[str, Any]:
        """Idempotently ingest CMS Inpatient Hospitals by Geography and Service rows."""
        t0 = time.perf_counter()
        if not rows:
            raise DRGValidationError(
                "EMPTY_BENCHMARKS", "rows", "At least one CMS benchmark row is required."
            )

        now = _utc_now_iso()
        prepared: list[tuple[Any, ...]] = []
        for idx, row in enumerate(rows):
            raw_drg = str(row.get("DRG_Cd") or row.get("drg_code") or "").strip()
            if not raw_drg:
                raise DRGValidationError(
                    "MISSING_DRG_CODE", f"rows[{idx}].DRG_Cd", "Missing DRG_Cd in benchmark row."
                )
            drg_digits = "".join(ch for ch in raw_drg if ch.isdigit())
            if not drg_digits:
                raise DRGValidationError(
                    "INVALID_DRG_CODE", f"rows[{idx}].DRG_Cd", f"Invalid DRG code {raw_drg!r}."
                )
            drg_code = drg_digits.zfill(3)

            geo_level = str(
                row.get("Rndrng_Prvdr_Geo_Lvl") or row.get("geo_level") or "National"
            ).strip()
            geo_code = (
                str(row.get("Rndrng_Prvdr_Geo_Cd") or row.get("geo_code") or "National").strip()
                or "National"
            )
            geo_name = (
                str(row.get("Rndrng_Prvdr_Geo_Desc") or row.get("geo_name") or geo_code).strip()
                or geo_code
            )

            try:
                discharge_count = Decimal(
                    str(row.get("Tot_Dschrgs") or row.get("total_discharges") or 0)
                    .replace(",", "")
                    .strip()
                )
                if (
                    not discharge_count.is_finite()
                    or not 0 <= discharge_count <= MAX_SQLITE_INT
                    or discharge_count != discharge_count.to_integral_value()
                ):
                    raise ValueError("Invalid discharge count.")
                tot_dschrgs = int(discharge_count)
                avg_chrg = float(
                    str(row.get("Avg_Submtd_Cvrd_Chrg") or row.get("avg_covered_charges") or 0.0)
                    .replace("$", "")
                    .replace(",", "")
                    .strip()
                )
                avg_tot = float(
                    str(row.get("Avg_Tot_Pymt_Amt") or row.get("avg_total_payments") or 0.0)
                    .replace("$", "")
                    .replace(",", "")
                    .strip()
                )
                avg_mdcr = float(
                    str(row.get("Avg_Mdcr_Pymt_Amt") or row.get("avg_medicare_payments") or 0.0)
                    .replace("$", "")
                    .replace(",", "")
                    .strip()
                )
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise DRGValidationError(
                    "INVALID_BENCHMARK_METRIC",
                    f"rows[{idx}]",
                    f"Invalid numerical value in benchmark row {idx}.",
                ) from exc

            explicit_weight = row.get("relative_weight")
            if explicit_weight is not None:
                rel_weight = round(float(explicit_weight), 4)
            elif avg_tot > 0:
                rel_weight = round(avg_tot / self.base_rate_usd, 4)
            else:
                rel_weight = 1.0

            meta = engine.get_drg_meta(drg_code) if engine is not None else {}
            drg_desc = str(
                row.get("DRG_Desc")
                or row.get("drg_desc")
                or meta.get("desc")
                or f"MS-DRG {drg_code}"
            ).strip()
            mdc_code = str(row.get("mdc_code") or meta.get("mdc") or "").strip()
            is_surg = int(bool(row.get("is_surgical", meta.get("is_surgical", False))))
            source_name = str(row.get("source_name") or "cms_public").strip()

            prepared.append(
                (
                    geo_level,
                    geo_code,
                    geo_name,
                    drg_code,
                    drg_desc,
                    mdc_code,
                    is_surg,
                    tot_dschrgs,
                    round(avg_chrg, 2),
                    round(avg_tot, 2),
                    round(avg_mdcr, 2),
                    rel_weight,
                    source_name,
                    now,
                )
            )

        with self._session(write=True) as conn:
            conn.executemany(
                """
                INSERT INTO cms_drg_benchmarks (
                    geo_level, geo_code, geo_name, drg_code, drg_desc, mdc_code, is_surgical,
                    total_discharges, avg_covered_charges, avg_total_payments,
                    avg_medicare_payments, relative_weight, source_name, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(geo_level, geo_code, drg_code) DO UPDATE SET
                    geo_name = excluded.geo_name,
                    drg_desc = excluded.drg_desc,
                    mdc_code = CASE
                        WHEN excluded.mdc_code != '' THEN excluded.mdc_code
                        ELSE cms_drg_benchmarks.mdc_code
                    END,
                    is_surgical = excluded.is_surgical,
                    total_discharges = excluded.total_discharges,
                    avg_covered_charges = excluded.avg_covered_charges,
                    avg_total_payments = excluded.avg_total_payments,
                    avg_medicare_payments = excluded.avg_medicare_payments,
                    relative_weight = excluded.relative_weight,
                    source_name = excluded.source_name,
                    updated_at = excluded.updated_at
                """,
                prepared,
            )
            total_row = conn.execute("SELECT COUNT(*) AS cnt FROM cms_drg_benchmarks").fetchone()
            total_benchmarks = int(total_row["cnt"]) if total_row is not None else len(prepared)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "upserted_count": len(prepared),
            "total_benchmarks": total_benchmarks,
            "elapsed_ms": elapsed_ms,
        }

    def lookup_benchmark(
        self,
        drg_code: str,
        geo_code: str = "National",
        *,
        is_surgical: bool = False,
        severity_tier: str = "UNSPECIFIED",
    ) -> BenchmarkQuote:
        """Resolve CMS weight and payment quote for a DRG & geography with clean fallback."""
        clean_drg = str(drg_code).strip().zfill(3)
        clean_geo = str(geo_code or "National").strip() or "National"

        with self._session() as conn:
            row = conn.execute(
                """
                SELECT relative_weight, avg_total_payments, avg_covered_charges,
                       avg_medicare_payments, geo_code, source_name
                FROM cms_drg_benchmarks
                WHERE drg_code = ? AND geo_code = ?
                ORDER BY CASE WHEN geo_level = 'National' THEN 0 ELSE 1 END
                LIMIT 1
                """,
                (clean_drg, clean_geo),
            ).fetchone()

            if row is None and clean_geo != "National":
                row = conn.execute(
                    """
                    SELECT relative_weight, avg_total_payments, avg_covered_charges,
                           avg_medicare_payments, geo_code, source_name
                    FROM cms_drg_benchmarks
                    WHERE drg_code = ? AND geo_level = 'National'
                    LIMIT 1
                    """,
                    (clean_drg,),
                ).fetchone()

        if row is not None:
            weight = float(row["relative_weight"])
            avg_tot = float(row["avg_total_payments"])
            avg_chrg = float(row["avg_covered_charges"])
            avg_mdcr = float(row["avg_medicare_payments"])
            return BenchmarkQuote(
                weight=round(weight, 4),
                expected_payment_usd=round(
                    avg_tot if avg_tot > 0 else weight * self.base_rate_usd, 2
                ),
                avg_covered_charge_usd=round(avg_chrg, 2),
                avg_total_payment_usd=round(avg_tot, 2),
                avg_medicare_payment_usd=round(avg_mdcr, 2),
                geo_code=str(row["geo_code"]),
                benchmark_source=str(row["source_name"]),
            )

        weight = _fallback_weight(clean_drg, is_surgical, severity_tier)
        expected = round(weight * self.base_rate_usd, 2)
        return BenchmarkQuote(
            weight=round(weight, 4),
            expected_payment_usd=expected,
            avg_covered_charge_usd=round(expected * 3.1, 2),
            avg_total_payment_usd=expected,
            avg_medicare_payment_usd=round(expected * 0.87, 2),
            geo_code="National",
            benchmark_source="tier_baseline",
        )

    def ingest_cases(
        self,
        cases: Sequence[Mapping[str, Any]],
        engine_manager: FastDRGAllVers,
        *,
        default_version: str = "v43.1",
        run_audit: bool = True,
        check_upstream_parity: bool = False,
    ) -> dict[str, Any]:
        """Idempotently group, audit, redact PHI, and upsert inpatient encounters."""
        t0 = time.perf_counter()
        auditor = UpcodingAuditor(
            price_lookup=lambda drg, geo: (
                (q := self.lookup_benchmark(drg, geo)).weight,
                q.expected_payment_usd,
            )
        )

        ingested_count = 0
        updated_count = 0
        skipped_invalid_count = 0
        alerts_generated = 0
        errors: list[dict[str, Any]] = []
        sample_redacted: list[dict[str, Any]] = []
        now = _utc_now_iso()

        with self._session(write=True) as conn:
            for idx, item in enumerate(cases):
                encounter_key = str(
                    item.get("encounter_key") or item.get("hadm_id") or f"CASE-{idx:04d}"
                ).strip()
                if not encounter_key:
                    skipped_invalid_count += 1
                    errors.append(
                        {
                            "index": idx,
                            "encounter_key": "",
                            "error": "encounter_key cannot be empty",
                        }
                    )
                    continue

                raw_version = item.get("version")
                service_date = item.get("service_date")
                try:
                    if service_date:
                        target_ver = engine_manager.resolve_version_for_date(str(service_date))
                    else:
                        target_ver = str(raw_version or default_version)
                    engine = engine_manager.get_engine(target_ver)
                except DRGValidationError as exc:
                    skipped_invalid_count += 1
                    errors.append(
                        {
                            "index": idx,
                            "encounter_key": pseudonymize_identifier(encounter_key, "ENC"),
                            "error": exc.code,
                        }
                    )
                    continue

                dx_lst = item.get("diagnoses") or []
                pr_lst = item.get("procedures") or []
                gender = str(item.get("gender") or "F")
                is_alive = bool(item.get("is_alive", True))
                poa = item.get("poa")
                discharge_status = str(item.get("discharge_status") or "01")
                geo_code = str(item.get("geo_code") or "National").strip() or "National"
                recorded_drg_raw = item.get("recorded_drg")
                recorded_drg = (
                    str(recorded_drg_raw).strip().zfill(3)
                    if recorded_drg_raw is not None and str(recorded_drg_raw).strip()
                    else None
                )
                submitted_charge = (
                    float(item["submitted_charge_usd"])
                    if item.get("submitted_charge_usd") is not None
                    else None
                )
                hospital_payment = (
                    float(item["hospital_payment_usd"])
                    if item.get("hospital_payment_usd") is not None
                    else None
                )

                try:
                    if run_audit:
                        report: SensitivityReport = auditor.audit_encounter(
                            engine,
                            dx_lst,
                            pr_lst,
                            gender=gender,
                            is_alive=is_alive,
                            poa=poa,
                            discharge_status=discharge_status,
                            geo_code=geo_code,
                            recorded_drg=recorded_drg,
                            hospital_payment_usd=hospital_payment,
                        )
                        grouped = report.baseline_result
                        case_alerts = report.alerts
                    else:
                        grouped = engine.group_case(
                            dx_lst,
                            pr_lst,
                            gender=gender,
                            is_alive=is_alive,
                            poa=poa,
                            discharge_status=discharge_status,
                        )
                        case_alerts = ()
                except DRGValidationError as exc:
                    skipped_invalid_count += 1
                    errors.append(
                        {
                            "index": idx,
                            "encounter_key": pseudonymize_identifier(encounter_key, "ENC"),
                            "error": exc.code,
                        }
                    )
                    continue

                quote = self.lookup_benchmark(
                    grouped.drg_code,
                    geo_code,
                    is_surgical=grouped.is_surgical,
                    severity_tier=grouped.severity_tier,
                )
                charge_var = (
                    round(submitted_charge - quote.avg_covered_charge_usd, 2)
                    if submitted_charge is not None
                    else None
                )
                pay_var = (
                    round(hospital_payment - quote.expected_payment_usd, 2)
                    if hospital_payment is not None
                    else None
                )

                upstream_drg_code: str | None = None
                parity_match: int | None = None
                if check_upstream_parity:
                    up_drg, _ = engine.compare_with_upstream(
                        grouped.normalized_diagnoses,
                        grouped.normalized_procedures,
                        gender=gender,
                        is_alive=is_alive,
                        poa=list(grouped.normalized_poa) if grouped.normalized_poa else None,
                        discharge_status=discharge_status,
                    )
                    upstream_drg_code = up_drg
                    parity_match = 1 if up_drg == grouped.drg_code else 0

                patient_token = pseudonymize_identifier(
                    str(item.get("patient_ref") or item.get("subject_id") or encounter_key), "PT"
                )
                case_id = encounter_key
                notes_raw = str(item.get("notes") or "")
                redacted_notes, _ = redact_phi_text(notes_raw)
                source_system = str(item.get("source_system") or "api").strip() or "api"
                service_year = str(service_date)[:4] if service_date else None

                existing = conn.execute(
                    "SELECT case_id FROM inpatient_cases WHERE encounter_key = ?",
                    (encounter_key,),
                ).fetchone()

                if existing is None:
                    ingested_count += 1
                    conn.execute(
                        """
                        INSERT INTO inpatient_cases (
                            case_id, encounter_key, patient_token, service_date, drg_version,
                            gender, is_alive, discharge_status, submitted_charge_usd,
                            hospital_payment_usd, recorded_drg, geo_code, source_system,
                            redacted_notes, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            case_id,
                            encounter_key,
                            patient_token,
                            service_year,
                            grouped.version,
                            gender.strip().upper(),
                            1 if is_alive else 0,
                            discharge_status.strip().upper(),
                            submitted_charge,
                            hospital_payment,
                            recorded_drg,
                            geo_code,
                            source_system,
                            redacted_notes,
                            now,
                            now,
                        ),
                    )
                else:
                    updated_count += 1
                    case_id = str(existing["case_id"])
                    conn.execute(
                        """
                        UPDATE inpatient_cases SET
                            patient_token = ?,
                            service_date = ?,
                            drg_version = ?,
                            gender = ?,
                            is_alive = ?,
                            discharge_status = ?,
                            submitted_charge_usd = ?,
                            hospital_payment_usd = ?,
                            recorded_drg = ?,
                            geo_code = ?,
                            source_system = ?,
                            redacted_notes = ?,
                            updated_at = ?
                        WHERE case_id = ?
                        """,
                        (
                            patient_token,
                            service_year,
                            grouped.version,
                            gender.strip().upper(),
                            1 if is_alive else 0,
                            discharge_status.strip().upper(),
                            submitted_charge,
                            hospital_payment,
                            recorded_drg,
                            geo_code,
                            source_system,
                            redacted_notes,
                            now,
                            case_id,
                        ),
                    )
                    conn.execute("DELETE FROM case_diagnoses WHERE case_id = ?", (case_id,))
                    conn.execute("DELETE FROM case_procedures WHERE case_id = ?", (case_id,))
                    conn.execute("DELETE FROM upcoding_alerts WHERE case_id = ?", (case_id,))

                dx_rows = [
                    (
                        case_id,
                        seq + 1,
                        norm_code,
                        str(dx_lst[seq]) if seq < len(dx_lst) else norm_code,
                        grouped.normalized_poa[seq] if seq < len(grouped.normalized_poa) else "Y",
                        1 if seq == 0 else 0,
                    )
                    for seq, norm_code in enumerate(grouped.normalized_diagnoses)
                ]
                if dx_rows:
                    conn.executemany(
                        """
                        INSERT INTO case_diagnoses (
                            case_id, seq_num, icd_code, raw_code, poa_flag, is_principal
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        dx_rows,
                    )

                pr_rows = [
                    (
                        case_id,
                        seq + 1,
                        norm_code,
                        str(pr_lst[seq]) if seq < len(pr_lst) else norm_code,
                    )
                    for seq, norm_code in enumerate(grouped.normalized_procedures)
                ]
                if pr_rows:
                    conn.executemany(
                        """
                        INSERT INTO case_procedures (
                            case_id, seq_num, icd_code, raw_code
                        ) VALUES (?, ?, ?, ?)
                        """,
                        pr_rows,
                    )

                conn.execute(
                    """
                    INSERT INTO drg_assignments (
                        case_id, drg_version, drg_code, mdc_code, drg_title,
                        is_surgical, is_medical, severity_tier, cms_weight,
                        cms_expected_payment_usd, cms_reference_charge_usd,
                        charge_variance_usd, payment_variance_usd, benchmark_source,
                        upstream_drg_code, parity_match, latency_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(case_id) DO UPDATE SET
                        drg_version = excluded.drg_version,
                        drg_code = excluded.drg_code,
                        mdc_code = excluded.mdc_code,
                        drg_title = excluded.drg_title,
                        is_surgical = excluded.is_surgical,
                        is_medical = excluded.is_medical,
                        severity_tier = excluded.severity_tier,
                        cms_weight = excluded.cms_weight,
                        cms_expected_payment_usd = excluded.cms_expected_payment_usd,
                        cms_reference_charge_usd = excluded.cms_reference_charge_usd,
                        charge_variance_usd = excluded.charge_variance_usd,
                        payment_variance_usd = excluded.payment_variance_usd,
                        benchmark_source = excluded.benchmark_source,
                        upstream_drg_code = excluded.upstream_drg_code,
                        parity_match = excluded.parity_match,
                        latency_ms = excluded.latency_ms
                    """,
                    (
                        case_id,
                        grouped.version,
                        grouped.drg_code,
                        grouped.mdc_code,
                        grouped.drg_title,
                        1 if grouped.is_surgical else 0,
                        1 if grouped.is_medical else 0,
                        grouped.severity_tier,
                        quote.weight,
                        quote.expected_payment_usd,
                        quote.avg_covered_charge_usd,
                        charge_var,
                        pay_var,
                        quote.benchmark_source,
                        upstream_drg_code,
                        parity_match,
                        grouped.latency_ms,
                    ),
                )

                for a_idx, alert in enumerate(case_alerts):
                    alert_id = f"{case_id}::{alert.alert_type}::{a_idx}"
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO upcoding_alerts (
                            alert_id, case_id, drg_version, alert_type, severity,
                            driver_dx, baseline_drg, counterfactual_drg,
                            delta_payment_usd, detail, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            alert_id,
                            case_id,
                            grouped.version,
                            alert.alert_type,
                            alert.severity,
                            alert.driver_dx,
                            alert.baseline_drg,
                            alert.counterfactual_drg,
                            alert.delta_payment_usd,
                            alert.detail,
                            now,
                        ),
                    )
                    alerts_generated += 1

                if len(sample_redacted) < 5:
                    sample_redacted.append(
                        {
                            "case_id": pseudonymize_identifier(case_id, "ENC"),
                            "patient_token": patient_token,
                            "drg_code": grouped.drg_code,
                            "mdc_code": grouped.mdc_code,
                            "cms_weight": quote.weight,
                            "cms_expected_payment_usd": quote.expected_payment_usd,
                            "redacted_notes": redacted_notes,
                        }
                    )

            stats = conn.execute(
                """
                SELECT COUNT(*) AS total_cases, AVG(cms_weight) AS cmi
                FROM drg_assignments
                """
            ).fetchone()
            total_cases_in_db = int(stats["total_cases"]) if stats is not None else 0
            cmi = (
                round(float(stats["cmi"]), 4)
                if stats is not None and stats["cmi"] is not None
                else 0.0
            )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return {
            "ingested_count": ingested_count,
            "updated_count": updated_count,
            "skipped_invalid_count": skipped_invalid_count,
            "alerts_generated": alerts_generated,
            "cmi": cmi,
            "total_cases_in_db": total_cases_in_db,
            "elapsed_ms": elapsed_ms,
            "sample_redacted_records": sample_redacted,
            "errors": errors,
        }

    def get_counts(self) -> dict[str, int]:
        with self._session() as conn:
            c_row = conn.execute("SELECT COUNT(*) AS cnt FROM inpatient_cases").fetchone()
            b_row = conn.execute("SELECT COUNT(*) AS cnt FROM cms_drg_benchmarks").fetchone()
            a_row = conn.execute("SELECT COUNT(*) AS cnt FROM upcoding_alerts").fetchone()
            return {
                "case_count": int(c_row["cnt"]) if c_row else 0,
                "benchmark_count": int(b_row["cnt"]) if b_row else 0,
                "alert_count": int(a_row["cnt"]) if a_row else 0,
            }

    def get_cohort_analytics(
        self,
        *,
        version: str | None = None,
        source_system: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Compute Case Mix Index, MDC breakdown, surgical split, and CMS payment variance."""
        clauses: list[str] = []
        params: list[Any] = []
        if version:
            clauses.append("a.drg_version = ?")
            params.append(version)
        if source_system:
            clauses.append("c.source_system = ?")
            params.append(source_system)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._session() as conn:
            summary = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_cases,
                    AVG(a.cms_weight) AS cmi,
                    AVG(a.cms_expected_payment_usd) AS avg_cms_payment,
                    AVG(c.hospital_payment_usd) AS avg_hosp_payment,
                    AVG(c.submitted_charge_usd) AS avg_sub_charge,
                    SUM(
                        CASE
                            WHEN a.payment_variance_usd IS NOT NULL THEN a.payment_variance_usd
                            ELSE 0
                        END
                    ) AS total_pay_var,
                    SUM(CASE WHEN a.payment_variance_usd > 0 THEN 1 ELSE 0 END) AS overrun_cases,
                    SUM(
                        CASE WHEN a.payment_variance_usd IS NOT NULL THEN 1 ELSE 0 END
                    ) AS priced_cases,
                    SUM(a.is_surgical) AS surgical_cases,
                    SUM(a.is_medical) AS medical_cases
                FROM drg_assignments a
                JOIN inpatient_cases c ON c.case_id = a.case_id
                {where_sql}
                """,
                params,
            ).fetchone()

            total_cases = int(summary["total_cases"]) if summary and summary["total_cases"] else 0
            cmi = round(float(summary["cmi"]), 4) if summary and summary["cmi"] is not None else 0.0
            avg_cms_payment = (
                round(float(summary["avg_cms_payment"]), 2)
                if summary and summary["avg_cms_payment"] is not None
                else 0.0
            )
            avg_hosp_payment = (
                round(float(summary["avg_hosp_payment"]), 2)
                if summary and summary["avg_hosp_payment"] is not None
                else 0.0
            )
            avg_sub_charge = (
                round(float(summary["avg_sub_charge"]), 2)
                if summary and summary["avg_sub_charge"] is not None
                else 0.0
            )
            total_pay_var = (
                round(float(summary["total_pay_var"]), 2)
                if summary and summary["total_pay_var"] is not None
                else 0.0
            )
            overrun_cases = (
                int(summary["overrun_cases"]) if summary and summary["overrun_cases"] else 0
            )
            priced_cases = (
                int(summary["priced_cases"]) if summary and summary["priced_cases"] else 0
            )
            surgical_cases = (
                int(summary["surgical_cases"]) if summary and summary["surgical_cases"] else 0
            )
            medical_cases = (
                int(summary["medical_cases"]) if summary and summary["medical_cases"] else 0
            )

            mdc_rows = conn.execute(
                f"""
                SELECT
                    a.mdc_code AS mdc_code,
                    COUNT(*) AS case_count,
                    AVG(a.cms_weight) AS avg_weight
                FROM drg_assignments a
                JOIN inpatient_cases c ON c.case_id = a.case_id
                {where_sql}
                GROUP BY a.mdc_code
                ORDER BY case_count DESC, a.mdc_code ASC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()

            top_drg_rows = conn.execute(
                f"""
                SELECT
                    a.drg_code AS drg_code,
                    MAX(a.drg_title) AS drg_title,
                    COUNT(*) AS case_count,
                    AVG(a.cms_weight) AS avg_weight,
                    AVG(a.cms_expected_payment_usd) AS cms_avg_payment_usd,
                    AVG(c.hospital_payment_usd) AS hospital_avg_payment_usd,
                    AVG(a.payment_variance_usd) AS avg_variance_usd
                FROM drg_assignments a
                JOIN inpatient_cases c ON c.case_id = a.case_id
                {where_sql}
                GROUP BY a.drg_code
                ORDER BY case_count DESC, avg_weight DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()

            overrun_rows = conn.execute(
                f"""
                SELECT
                    c.case_id,
                    c.patient_token,
                    a.drg_code,
                    c.recorded_drg,
                    a.cms_expected_payment_usd,
                    c.hospital_payment_usd,
                    a.payment_variance_usd,
                    c.submitted_charge_usd
                FROM drg_assignments a
                JOIN inpatient_cases c ON c.case_id = a.case_id
                {where_sql}
                {"AND" if where_sql else "WHERE"} a.payment_variance_usd > 0
                ORDER BY a.payment_variance_usd DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()

        return {
            "total_cases": total_cases,
            "cmi": cmi,
            "avg_cms_expected_payment_usd": avg_cms_payment,
            "avg_hospital_payment_usd": avg_hosp_payment,
            "avg_submitted_charge_usd": avg_sub_charge,
            "total_payment_variance_usd": total_pay_var,
            "overrun_case_count": overrun_cases,
            "overrun_rate_pct": round((overrun_cases / priced_cases) * 100.0, 2)
            if priced_cases
            else 0.0,
            "surgical_cases": surgical_cases,
            "medical_cases": medical_cases,
            "surgical_share_pct": round((surgical_cases / total_cases) * 100.0, 2)
            if total_cases
            else 0.0,
            "mdc_distribution": [
                {
                    "mdc_code": str(r["mdc_code"]),
                    "mdc_title": MDC_TITLES.get(str(r["mdc_code"]), f"MDC {r['mdc_code']}"),
                    "case_count": int(r["case_count"]),
                    "share_pct": round((int(r["case_count"]) / total_cases) * 100.0, 2)
                    if total_cases
                    else 0.0,
                    "avg_weight": round(float(r["avg_weight"]), 4),
                }
                for r in mdc_rows
            ],
            "top_drgs": [
                {
                    "drg_code": str(r["drg_code"]),
                    "drg_title": str(r["drg_title"]),
                    "case_count": int(r["case_count"]),
                    "avg_weight": round(float(r["avg_weight"]), 4),
                    "cms_avg_payment_usd": round(float(r["cms_avg_payment_usd"]), 2),
                    "hospital_avg_payment_usd": (
                        round(float(r["hospital_avg_payment_usd"]), 2)
                        if r["hospital_avg_payment_usd"] is not None
                        else None
                    ),
                    "variance_usd": (
                        round(float(r["avg_variance_usd"]), 2)
                        if r["avg_variance_usd"] is not None
                        else None
                    ),
                }
                for r in top_drg_rows
            ],
            "top_overrun_cases": [
                {
                    "case_id": pseudonymize_identifier(str(r["case_id"]), "ENC"),
                    "patient_token": str(r["patient_token"]),
                    "drg_code": str(r["drg_code"]),
                    "recorded_drg": r["recorded_drg"],
                    "cms_expected_payment_usd": round(float(r["cms_expected_payment_usd"]), 2),
                    "hospital_payment_usd": (
                        round(float(r["hospital_payment_usd"]), 2)
                        if r["hospital_payment_usd"] is not None
                        else None
                    ),
                    "payment_variance_usd": round(float(r["payment_variance_usd"]), 2),
                    "submitted_charge_usd": (
                        round(float(r["submitted_charge_usd"]), 2)
                        if r["submitted_charge_usd"] is not None
                        else None
                    ),
                }
                for r in overrun_rows
            ],
        }

    def query_upcoding_alerts(
        self,
        *,
        severity: str | None = None,
        alert_type: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Return stored Safe-Harbor redacted upcoding and POA compliance alerts."""
        clauses: list[str] = []
        params: list[Any] = []
        if severity:
            clauses.append("u.severity = ?")
            params.append(severity.strip().upper())
        if alert_type:
            clauses.append("u.alert_type = ?")
            params.append(alert_type.strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._session() as conn:
            agg = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total_alerts,
                    SUM(CASE WHEN u.severity = 'HIGH' THEN 1 ELSE 0 END) AS high_risk_count,
                    SUM(
                        CASE
                            WHEN u.alert_type = 'POA_HAC_EXCLUSION_VIOLATION' THEN 1
                            ELSE 0
                        END
                    ) AS poa_violation_count,
                    SUM(
                        CASE
                            WHEN u.alert_type = 'RECORDED_DRG_UPCODE_VARIANCE' THEN 1
                            ELSE 0
                        END
                    ) AS recorded_mismatch_count,
                    SUM(u.delta_payment_usd) AS total_at_risk_usd
                FROM upcoding_alerts u
                {where_sql}
                """,
                params,
            ).fetchone()

            rows = conn.execute(
                f"""
                SELECT
                    u.alert_id,
                    u.case_id,
                    c.patient_token,
                    u.drg_version,
                    u.alert_type,
                    u.severity,
                    u.driver_dx,
                    u.baseline_drg,
                    u.counterfactual_drg,
                    u.delta_payment_usd,
                    u.detail,
                    u.created_at
                FROM upcoding_alerts u
                JOIN inpatient_cases c ON c.case_id = u.case_id
                {where_sql}
                ORDER BY
                    CASE u.severity WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 ELSE 2 END,
                    u.delta_payment_usd DESC
                LIMIT ?
                """,
                [*params, limit],
            ).fetchall()

        return {
            "total_alerts": int(agg["total_alerts"]) if agg and agg["total_alerts"] else 0,
            "high_risk_count": int(agg["high_risk_count"]) if agg and agg["high_risk_count"] else 0,
            "poa_violation_count": (
                int(agg["poa_violation_count"]) if agg and agg["poa_violation_count"] else 0
            ),
            "recorded_mismatch_count": (
                int(agg["recorded_mismatch_count"]) if agg and agg["recorded_mismatch_count"] else 0
            ),
            "total_at_risk_usd": (
                round(float(agg["total_at_risk_usd"]), 2)
                if agg and agg["total_at_risk_usd"] is not None
                else 0.0
            ),
            "alerts": [
                {
                    "alert_id": pseudonymize_identifier(str(r["alert_id"]), "ALERT"),
                    "case_id": pseudonymize_identifier(str(r["case_id"]), "ENC"),
                    "patient_token": str(r["patient_token"]),
                    "drg_version": str(r["drg_version"]),
                    "alert_type": str(r["alert_type"]),
                    "severity": str(r["severity"]),
                    "driver_dx": r["driver_dx"],
                    "baseline_drg": str(r["baseline_drg"]),
                    "counterfactual_drg": r["counterfactual_drg"],
                    "delta_payment_usd": round(float(r["delta_payment_usd"]), 2),
                    "detail": str(r["detail"]),
                    "created_at": str(r["created_at"]),
                }
                for r in rows
            ],
        }

    def query_benchmarks(
        self,
        *,
        drg_code: str | None = None,
        geo_level: str | None = None,
        geo_code: str | None = None,
        q: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Paginated query over CMS MS-DRG reference reimbursement rows."""
        clauses: list[str] = []
        params: list[Any] = []
        if drg_code:
            clauses.append("drg_code = ?")
            params.append(drg_code.strip().zfill(3))
        if geo_level:
            clauses.append("geo_level = ?")
            params.append(geo_level.strip())
        if geo_code:
            clauses.append("geo_code = ?")
            params.append(geo_code.strip())
        if q:
            like_q = f"%{q.strip()}%"
            clauses.append("(drg_code LIKE ? OR drg_desc LIKE ? OR geo_name LIKE ?)")
            params.extend([like_q, like_q, like_q])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._session() as conn:
            cnt_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM cms_drg_benchmarks {where_sql}",
                params,
            ).fetchone()
            geo_rows = conn.execute(
                "SELECT DISTINCT geo_level FROM cms_drg_benchmarks ORDER BY geo_level ASC"
            ).fetchall()
            nat_row = conn.execute(
                "SELECT SUM(avg_total_payments * total_discharges) / "
                "NULLIF(SUM(CAST(total_discharges AS REAL)), 0.0) AS avg_pay "
                "FROM cms_drg_benchmarks "
                "WHERE geo_level = 'National' AND source_name != 'bundled_cms_seed'"
            ).fetchone()
            rows = conn.execute(
                f"""
                SELECT
                    geo_level, geo_code, geo_name, drg_code, drg_desc, mdc_code, is_surgical,
                    total_discharges, avg_covered_charges, avg_total_payments,
                    avg_medicare_payments, relative_weight, source_name
                FROM cms_drg_benchmarks
                {where_sql}
                ORDER BY relative_weight DESC, drg_code ASC, geo_code ASC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

        return {
            "total_rows": int(cnt_row["cnt"]) if cnt_row else 0,
            "geo_levels": [str(r["geo_level"]) for r in geo_rows],
            "national_avg_payment_usd": (
                round(float(nat_row["avg_pay"]), 2)
                if nat_row and nat_row["avg_pay"] is not None
                else 0.0
            ),
            "items": [
                {
                    "geo_level": str(r["geo_level"]),
                    "geo_code": str(r["geo_code"]),
                    "geo_name": str(r["geo_name"]),
                    "drg_code": str(r["drg_code"]),
                    "drg_desc": str(r["drg_desc"]),
                    "mdc_code": str(r["mdc_code"]),
                    "is_surgical": bool(r["is_surgical"]),
                    "total_discharges": int(r["total_discharges"]),
                    "avg_covered_charges": round(float(r["avg_covered_charges"]), 2),
                    "avg_total_payments": round(float(r["avg_total_payments"]), 2),
                    "avg_medicare_payments": round(float(r["avg_medicare_payments"]), 2),
                    "relative_weight": round(float(r["relative_weight"]), 4),
                    "source_name": str(r["source_name"]),
                }
                for r in rows
            ],
        }
