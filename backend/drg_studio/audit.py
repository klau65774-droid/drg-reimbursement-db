"""CC/MCC upcoding counterfactual auditor and HIPAA Safe-Harbor PHI redactor."""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from drg_studio.fast_drg import HAC_NONPAYABLE_POA_FLAGS, DRGGroupResult, FastDRGEngine

# Safe-Harbor patterns carefully scoped to avoid false positives on UUID4, SHA256,
# ICD-10-CM/PCS codes, DRG labels, and benign version dates.
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<![0-9a-fA-F-])(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]\d{3}[-.\s]\d{4}(?![0-9a-fA-F-])"
)
_LABELED_NAME_RE = re.compile(
    r"(?i)\b(patient\s+name|patient|full\s+name|beneficiary\s+name)"
    r"\s*[:=]\s*([A-Za-z][A-Za-z ,.'-]{1,60})"
)
_LABELED_ID_RE = re.compile(
    r"(?i)\b(mrn|medical\s+record(?:\s+no|\s+number)?|subscriber\s+id|member\s+id|medicare\s+id|mbi|policy\s+no|acct|account\s+no)\s*[:=#]?\s*([A-Z0-9-]{4,24})"
)
_LABELED_DATE_RE = re.compile(
    r"(?i)\b(dob|birth\s*date|date\s+of\s+birth|admit(?:ted|\s+date)?|discharge(?:\s+date)?)\s*[:=]?\s*(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})"
)
_LABELED_ADDR_RE = re.compile(r"(?i)\b(address|street|residence)\s*[:=]\s*([^\n;]{5,80})")
_LABELED_ZIP_RE = re.compile(
    r"(?i)\b(zip(?:\s*code)?|postal(?:\s*code)?)\s*[:=#]?\s*(\d{5}(?:-\d{4})?)"
)
_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")

_SAFE_HARBOR_SALT = b"drg-reimbursement-db-safe-harbor-v1"


def pseudonymize_identifier(raw_value: str | int | None, prefix: str = "PT") -> str:
    """Create a deterministic pseudonymized token without retaining raw patient identifiers."""
    if raw_value is None or str(raw_value).strip() == "":
        return f"{prefix}-ANONYMOUS"
    digest = hmac.new(
        _SAFE_HARBOR_SALT, str(raw_value).strip().encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return f"{prefix}-{digest[:12].upper()}"


def redact_phi_text(text: str) -> tuple[str, list[str]]:
    """Redact Safe-Harbor PHI identifiers from clinical or administrative text."""
    if not text:
        return "", []
    redacted = text
    categories: list[str] = []

    def _sub(pattern: re.Pattern[str], repl: Any, tag: str) -> None:
        nonlocal redacted
        updated, count = pattern.subn(repl, redacted)
        if count > 0:
            redacted = updated
            if tag not in categories:
                categories.append(tag)

    _sub(_SSN_RE, "[REDACTED_SSN]", "SSN")
    _sub(_EMAIL_RE, "[REDACTED_EMAIL]", "EMAIL")
    _sub(_PHONE_RE, "[REDACTED_PHONE]", "PHONE")
    _sub(_IPV4_RE, "[REDACTED_IP]", "IP_ADDRESS")
    _sub(_LABELED_NAME_RE, lambda m: f"{m.group(1)}: [REDACTED_NAME]", "NAME")
    _sub(_LABELED_ID_RE, lambda m: f"{m.group(1)}: [REDACTED_ID]", "MEDICAL_RECORD_ID")
    _sub(_LABELED_DATE_RE, lambda m: f"{m.group(1)}: [REDACTED_DATE]", "EXACT_DATE")
    _sub(_LABELED_ADDR_RE, lambda m: f"{m.group(1)}: [REDACTED_ADDRESS]", "STREET_ADDRESS")
    _sub(
        _LABELED_ZIP_RE,
        lambda m: f"{m.group(1)}: {m.group(2)[:3]}XX",
        "ZIP_CODE",
    )
    return redacted, categories


def redact_phi_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Apply HIPAA Safe-Harbor redaction to an exported inpatient record dictionary."""
    out: dict[str, Any] = {}
    direct_redact_fields = {
        "patient_name",
        "name",
        "first_name",
        "last_name",
        "ssn",
        "email",
        "phone",
        "phone_number",
        "mrn",
        "member_id",
        "subscriber_id",
        "address",
        "street_address",
    }
    date_fields = {"dob", "birth_date", "date_of_birth", "admittime", "dischtime"}
    redacted_categories: set[str] = set()

    for key, val in record.items():
        low_key = key.lower()
        if low_key in {"subject_id", "patient_id", "patient_ref"}:
            out["patient_token"] = pseudonymize_identifier(
                str(val) if val is not None else None, "PT"
            )
            redacted_categories.add("PATIENT_ID")
        elif low_key in {"hadm_id", "encounter_id"}:
            out[key] = pseudonymize_identifier(str(val) if val is not None else None, "ENC")
            redacted_categories.add("ENCOUNTER_ID")
        elif low_key in direct_redact_fields:
            out[key] = f"[REDACTED_{low_key.upper()}]"
            redacted_categories.add(low_key.upper())
        elif low_key in date_fields:
            s_val = str(val) if val is not None else ""
            year_match = re.match(r"^(\d{4})", s_val.strip())
            out[key] = year_match.group(1) if year_match else "[REDACTED_DATE]"
            redacted_categories.add("EXACT_DATE")
        elif low_key in {"zip", "zip_code", "postal_code"}:
            s_val = str(val or "").strip()
            out[key] = f"{s_val[:3]}XX" if len(s_val) >= 3 else "[REDACTED_ZIP]"
            redacted_categories.add("ZIP_CODE")
        elif low_key in {"age", "anchor_age"} and isinstance(val, (int, float)):
            out[key] = "90+" if val >= 90 else int(val)
            if val >= 90:
                redacted_categories.add("AGE_90_PLUS")
        elif isinstance(val, str):
            clean_txt, cats = redact_phi_text(val)
            out[key] = clean_txt
            redacted_categories.update(cats)
        else:
            out[key] = val

    out["phi_redacted"] = True
    out["redacted_fields"] = sorted(redacted_categories)
    return out


@dataclass(frozen=True, slots=True)
class SeverityDriver:
    icd_code: str
    cc_level: str
    poa_flag: str
    counterfactual_drg: str
    baseline_drg: str
    delta_weight: float
    delta_payment_usd: float
    poa_flip_drg: str | None


@dataclass(frozen=True, slots=True)
class PoaExclusionFinding:
    icd_code: str
    cc_level: str
    poa_flag: str
    excluded_from_drg_elevation: bool
    would_elevate_if_poa_y: bool
    hypothetical_poa_y_drg: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class AuditAlertSpec:
    alert_type: str
    severity: str
    driver_dx: str | None
    baseline_drg: str
    counterfactual_drg: str | None
    delta_payment_usd: float
    detail: str


@dataclass(frozen=True, slots=True)
class SensitivityReport:
    baseline_result: DRGGroupResult
    baseline_weight: float
    baseline_expected_payment_usd: float
    has_severity_elevation: bool
    drivers: tuple[SeverityDriver, ...]
    poa_exclusions: tuple[PoaExclusionFinding, ...]
    upcoding_risk_level: str
    max_delta_payment_usd: float
    alerts: tuple[AuditAlertSpec, ...]


class UpcodingAuditor:
    """Leave-one-out CC/MCC counterfactual auditor & POA HAC compliance scanner."""

    def __init__(
        self,
        price_lookup: Callable[[str, str], tuple[float, float]] | None = None,
    ) -> None:
        self._price_lookup = price_lookup or (lambda _drg, _geo: (1.0, 6624.50))

    def audit_encounter(
        self,
        engine: FastDRGEngine,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str] = (),
        *,
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
        geo_code: str = "National",
        recorded_drg: str | None = None,
        hospital_payment_usd: float | None = None,
    ) -> SensitivityReport:
        """Isolate secondary diagnosis severity drivers and compliance risks."""
        baseline = engine.group_case(
            dx_lst,
            pr_lst,
            gender=gender,
            is_alive=is_alive,
            poa=poa,
            discharge_status=discharge_status,
        )
        base_weight, base_payment = self._price_lookup(baseline.drg_code, geo_code)

        norm_dx = list(baseline.normalized_diagnoses)
        norm_pr = list(baseline.normalized_procedures)
        norm_poa = list(baseline.normalized_poa)

        drivers: list[SeverityDriver] = []
        poa_exclusions: list[PoaExclusionFinding] = []
        alerts: list[AuditAlertSpec] = []

        if len(norm_dx) > 1:
            pdx = norm_dx[0]
            for idx in range(1, len(norm_dx)):
                sec_dx = norm_dx[idx]
                sec_poa = norm_poa[idx] if idx < len(norm_poa) else "Y"
                cc_meta = engine.get_cc_info(sec_dx, pdx)
                cc_level = str(cc_meta["level"]) if cc_meta else "NONE"
                has_hac = bool(cc_meta["has_hac"]) if cc_meta else False

                if cc_meta is not None and has_hac and sec_poa in HAC_NONPAYABLE_POA_FLAGS:
                    flipped_poa = list(norm_poa)
                    flipped_poa[idx] = "Y"
                    hyp_drg = engine.get_drg(
                        norm_dx,
                        norm_pr,
                        gender=gender,
                        is_alive=is_alive,
                        poa=flipped_poa,
                        discharge_status=discharge_status,
                    )
                    would_elevate = hyp_drg != baseline.drg_code
                    poa_exclusions.append(
                        PoaExclusionFinding(
                            icd_code=sec_dx,
                            cc_level=cc_level,
                            poa_flag=sec_poa,
                            excluded_from_drg_elevation=True,
                            would_elevate_if_poa_y=would_elevate,
                            hypothetical_poa_y_drg=hyp_drg if would_elevate else None,
                            reason=(
                                f"CMS HAC exclusion applied: {sec_dx} ({cc_level}) "
                                f"marked POA={sec_poa}; excluded from DRG elevation."
                            ),
                        )
                    )
                    if recorded_drg and recorded_drg.zfill(3) == hyp_drg and would_elevate:
                        _, rec_pay = self._price_lookup(recorded_drg.zfill(3), geo_code)
                        delta_pay = round(max(0.0, rec_pay - base_payment), 2)
                        alerts.append(
                            AuditAlertSpec(
                                alert_type="POA_HAC_EXCLUSION_VIOLATION",
                                severity="HIGH",
                                driver_dx=sec_dx,
                                baseline_drg=baseline.drg_code,
                                counterfactual_drg=recorded_drg.zfill(3),
                                delta_payment_usd=delta_pay,
                                detail=(
                                    f"Recorded DRG {recorded_drg.zfill(3)} matches POA=Y elevation "
                                    f"despite {sec_dx} ({cc_level}) flagged POA={sec_poa}."
                                ),
                            )
                        )

                dx_without = norm_dx[:idx] + norm_dx[idx + 1 :]
                poa_without = norm_poa[:idx] + norm_poa[idx + 1 :]
                cf_drg = engine.get_drg(
                    dx_without,
                    norm_pr,
                    gender=gender,
                    is_alive=is_alive,
                    poa=poa_without,
                    discharge_status=discharge_status,
                )
                if cf_drg != baseline.drg_code:
                    cf_weight, cf_payment = self._price_lookup(cf_drg, geo_code)
                    delta_w = round(base_weight - cf_weight, 4)
                    delta_p = round(base_payment - cf_payment, 2)

                    poa_flip_drg: str | None = None
                    if cc_meta is not None and has_hac and sec_poa == "Y":
                        poa_n = list(norm_poa)
                        poa_n[idx] = "N"
                        flipped = engine.get_drg(
                            norm_dx,
                            norm_pr,
                            gender=gender,
                            is_alive=is_alive,
                            poa=poa_n,
                            discharge_status=discharge_status,
                        )
                        if flipped != baseline.drg_code:
                            poa_flip_drg = flipped

                    drivers.append(
                        SeverityDriver(
                            icd_code=sec_dx,
                            cc_level=cc_level,
                            poa_flag=sec_poa,
                            counterfactual_drg=cf_drg,
                            baseline_drg=baseline.drg_code,
                            delta_weight=delta_w,
                            delta_payment_usd=delta_p,
                            poa_flip_drg=poa_flip_drg,
                        )
                    )

        drivers.sort(key=lambda d: (-d.delta_payment_usd, d.icd_code))
        max_delta_payment = round(max((d.delta_payment_usd for d in drivers), default=0.0), 2)

        if drivers and max_delta_payment > 0:
            top = drivers[0]
            sev = "HIGH" if (top.cc_level == "MCC" and max_delta_payment >= 3500.0) else "MEDIUM"
            alerts.append(
                AuditAlertSpec(
                    alert_type="CC_MCC_SEVERITY_DRIVER",
                    severity=sev,
                    driver_dx=top.icd_code,
                    baseline_drg=baseline.drg_code,
                    counterfactual_drg=top.counterfactual_drg,
                    delta_payment_usd=top.delta_payment_usd,
                    detail=(
                        f"Secondary {top.cc_level} {top.icd_code} (POA={top.poa_flag}) "
                        f"elevates DRG {top.counterfactual_drg} -> {top.baseline_drg} "
                        f"(+${top.delta_payment_usd:,.2f})."
                    ),
                )
            )

        if recorded_drg:
            rec_clean = recorded_drg.strip().zfill(3)
            if rec_clean != baseline.drg_code and not any(
                a.alert_type == "POA_HAC_EXCLUSION_VIOLATION" for a in alerts
            ):
                rec_w, rec_pay = self._price_lookup(rec_clean, geo_code)
                delta_rec = round(rec_pay - base_payment, 2)
                if delta_rec > 500.0 or rec_w > base_weight + 0.05:
                    alerts.append(
                        AuditAlertSpec(
                            alert_type="RECORDED_DRG_UPCODE_VARIANCE",
                            severity="HIGH" if delta_rec >= 4000.0 else "MEDIUM",
                            driver_dx=drivers[0].icd_code if drivers else None,
                            baseline_drg=baseline.drg_code,
                            counterfactual_drg=rec_clean,
                            delta_payment_usd=delta_rec,
                            detail=(
                                f"Hospital recorded DRG {rec_clean} exceeds computed DRG "
                                f"{baseline.drg_code} by +${delta_rec:,.2f}."
                            ),
                        )
                    )

        if hospital_payment_usd is not None and base_payment > 0:
            overrun = round(hospital_payment_usd - base_payment, 2)
            if overrun > max(2500.0, base_payment * 0.25):
                alerts.append(
                    AuditAlertSpec(
                        alert_type="CMS_PAYMENT_OVERRUN",
                        severity="HIGH" if overrun > base_payment * 0.5 else "MEDIUM",
                        driver_dx=drivers[0].icd_code if drivers else None,
                        baseline_drg=baseline.drg_code,
                        counterfactual_drg=None,
                        delta_payment_usd=overrun,
                        detail=(
                            f"Hospital payment ${hospital_payment_usd:,.2f} exceeds CMS "
                            f"reference ${base_payment:,.2f} by +${overrun:,.2f}."
                        ),
                    )
                )

        if any(a.severity == "HIGH" for a in alerts) or max_delta_payment >= 4500.0:
            risk_level = "HIGH"
        elif drivers or alerts:
            risk_level = "MEDIUM"
        else:
            risk_level = "LOW"

        return SensitivityReport(
            baseline_result=baseline,
            baseline_weight=round(base_weight, 4),
            baseline_expected_payment_usd=round(base_payment, 2),
            has_severity_elevation=bool(drivers),
            drivers=tuple(drivers),
            poa_exclusions=tuple(poa_exclusions),
            upcoding_risk_level=risk_level,
            max_delta_payment_usd=max_delta_payment,
            alerts=tuple(alerts),
        )
