"""FastAPI + OpenAPI v3 service layer for MS-DRG grouping, analytics, and audit."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from drg_studio.audit import UpcodingAuditor, redact_phi_record
from drg_studio.database import DEFAULT_BASE_RATE_USD, MAX_SQLITE_INT, DRGDatabase
from drg_studio.fast_drg import (
    UPSTREAM_BASELINE_SHA,
    DRGValidationError,
    FastDRGAllVers,
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


PoaInput = (
    Annotated[list[str], Field(max_length=64)]
    | Annotated[dict[str, str], Field(max_length=64)]
)
MAX_PAYMENT_USD = 1_000_000_000_000.0


class GroupRequest(_StrictModel):
    diagnoses: list[str] = Field(default_factory=list, max_length=64)
    procedures: list[str] = Field(default_factory=list, max_length=64)
    poa: PoaInput | None = None
    gender: Literal["F", "M", "f", "m"] = "F"
    is_alive: bool = True
    discharge_status: str = Field(default="01", min_length=2, max_length=2)
    version: str | None = None
    service_date: str | None = None
    submitted_charge_usd: float | None = Field(default=None, ge=0.0, le=MAX_PAYMENT_USD)
    hospital_payment_usd: float | None = Field(default=None, ge=0.0, le=MAX_PAYMENT_USD)
    geo_code: str = Field(default="National", min_length=1, max_length=32)
    include_sensitivity: bool = True
    include_upstream_parity: bool = True
    include_permutations: bool = False


class CmsBenchmarkQuoteModel(BaseModel):
    weight: float
    expected_payment_usd: float
    avg_covered_charge_usd: float
    avg_total_payment_usd: float
    avg_medicare_payment_usd: float
    geo_code: str
    benchmark_source: str
    charge_variance_usd: float | None
    payment_variance_usd: float | None


class UpstreamParityModel(BaseModel):
    checked: bool
    upstream_drg: str | None
    exact_match: bool | None
    fast_latency_ms: float
    upstream_latency_ms: float | None
    speedup_ratio: float | None


class SeverityDriverModel(BaseModel):
    icd_code: str
    cc_level: str
    poa_flag: str
    counterfactual_drg: str
    baseline_drg: str
    delta_weight: float
    delta_payment_usd: float
    poa_flip_drg: str | None


class PoaExclusionModel(BaseModel):
    icd_code: str
    cc_level: str
    poa_flag: str
    excluded_from_drg_elevation: bool
    would_elevate_if_poa_y: bool
    hypothetical_poa_y_drg: str | None
    reason: str


class SensitivitySummaryModel(BaseModel):
    has_severity_elevation: bool
    baseline_tier: str
    drivers: list[SeverityDriverModel]
    poa_exclusions: list[PoaExclusionModel]
    upcoding_risk_level: str
    max_delta_payment_usd: float


class PermutationModel(BaseModel):
    principal_diagnosis: str | None
    secondary_diagnoses: list[str]
    procedures: list[str]
    drg: str
    drg_title: str
    mdc: str
    matching_drgs: list[str]


class GroupResponse(BaseModel):
    drg_code: str
    drg_title: str
    mdc_code: str
    mdc_title: str
    version: str
    is_surgical: bool
    is_medical: bool
    severity_tier: str
    normalized_diagnoses: list[str]
    normalized_procedures: list[str]
    normalized_poa: list[str]
    pdx_truncated_from: str | None
    unmapped_diagnoses: list[str]
    unmapped_procedures: list[str]
    matching_drgs: list[str]
    cms_benchmark: CmsBenchmarkQuoteModel
    upstream_parity: UpstreamParityModel
    sensitivity: SensitivitySummaryModel | None
    principal_permutations: list[PermutationModel] | None


class InpatientCaseInput(_StrictModel):
    encounter_key: str = Field(..., min_length=1, max_length=128)
    patient_ref: str | None = Field(default=None, max_length=128)
    diagnoses: list[str] = Field(default_factory=list, max_length=64)
    procedures: list[str] = Field(default_factory=list, max_length=64)
    poa: PoaInput | None = None
    gender: Literal["F", "M", "f", "m"] = "F"
    is_alive: bool = True
    discharge_status: str = Field(default="01", min_length=2, max_length=2)
    service_date: str | None = None
    version: str | None = None
    submitted_charge_usd: float | None = Field(default=None, ge=0.0, le=MAX_PAYMENT_USD)
    hospital_payment_usd: float | None = Field(default=None, ge=0.0, le=MAX_PAYMENT_USD)
    recorded_drg: str | None = Field(default=None, pattern=r"^[0-9]{1,3}$")
    geo_code: str = Field(default="National", min_length=1, max_length=32)
    source_system: str = Field(default="api", min_length=1, max_length=64)
    notes: str | None = Field(default=None, max_length=4000)


class IngestCasesRequest(_StrictModel):
    cases: list[InpatientCaseInput] = Field(..., min_length=1, max_length=500)
    run_audit: bool = True


class AuditEncounterRequest(_StrictModel):
    diagnoses: list[str] = Field(default_factory=list, max_length=64)
    procedures: list[str] = Field(default_factory=list, max_length=64)
    poa: PoaInput | None = None
    gender: Literal["F", "M", "f", "m"] = "F"
    is_alive: bool = True
    discharge_status: str = Field(default="01", min_length=2, max_length=2)
    version: str | None = None
    service_date: str | None = None
    recorded_drg: str | None = Field(default=None, pattern=r"^[0-9]{1,3}$")
    hospital_payment_usd: float | None = Field(default=None, ge=0.0, le=MAX_PAYMENT_USD)
    geo_code: str = Field(default="National", min_length=1, max_length=32)
    patient_ref: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=4000)


class CmsBenchmarkInput(_StrictModel):
    DRG_Cd: str = Field(..., min_length=1, max_length=8)
    Rndrng_Prvdr_Geo_Lvl: str = Field(default="National", min_length=1, max_length=32)
    Rndrng_Prvdr_Geo_Cd: str = Field(default="National", min_length=1, max_length=32)
    Rndrng_Prvdr_Geo_Desc: str = Field(default="United States", min_length=1, max_length=128)
    DRG_Desc: str = Field(default="", max_length=512)
    Tot_Dschrgs: int = Field(default=0, ge=0, le=MAX_SQLITE_INT)
    Avg_Submtd_Cvrd_Chrg: float = Field(default=0.0, ge=0.0, le=MAX_PAYMENT_USD)
    Avg_Tot_Pymt_Amt: float = Field(default=0.0, ge=0.0, le=MAX_PAYMENT_USD)
    Avg_Mdcr_Pymt_Amt: float = Field(default=0.0, ge=0.0, le=MAX_PAYMENT_USD)
    relative_weight: float | None = Field(default=None, ge=0.0, le=MAX_PAYMENT_USD)


class BenchmarkIngestRequest(_StrictModel):
    rows: list[CmsBenchmarkInput] = Field(..., min_length=1, max_length=5000)


class ErrorDetail(BaseModel):
    code: str
    message: str
    details: dict[str, Any]


class ErrorEnvelope(BaseModel):
    error: ErrorDetail


PRESET_ENCOUNTERS: list[dict[str, Any]] = [
    {
        "id": "hip-mcc-elevation",
        "label": "Total Hip Replacement + Sepsis MCC Elevation",
        "summary": (
            "Secondary A41.9 elevates MS-DRG 470 -> 469 (+1.03 weight) "
            "with high counterfactual payment delta."
        ),
        "payload": {
            "diagnoses": ["M17.11", "A41.9", "I10"],
            "procedures": ["0SRC0J9"],
            "poa": ["Y", "Y", "Y"],
            "gender": "F",
            "is_alive": True,
            "discharge_status": "01",
            "version": "v43.1",
            "submitted_charge_usd": 94500.0,
            "hospital_payment_usd": 24800.0,
            "geo_code": "National",
        },
    },
    {
        "id": "hac-poa-exclusion",
        "label": "HAC POA='N' Severity Exclusion Guard",
        "summary": (
            "Hospital-acquired E08.00 (POA=N) is stripped from MCC elevation per CMS HAC policy."
        ),
        "payload": {
            "diagnoses": ["I21.A1", "E08.00", "D62"],
            "procedures": [],
            "poa": ["Y", "N", "Y"],
            "gender": "M",
            "is_alive": True,
            "discharge_status": "01",
            "version": "v43.1",
            "submitted_charge_usd": 49800.0,
            "hospital_payment_usd": 14200.0,
            "geo_code": "National",
        },
    },
    {
        "id": "cabg-cath-mcc",
        "label": "CABG + Cardiac Cath with Cardiogenic Shock MCC",
        "summary": (
            "Surgical DRG 233 precedence with R57.0 MCC driver and CMS "
            "national reimbursement variance."
        ),
        "payload": {
            "diagnoses": ["I21.4", "R57.0"],
            "procedures": ["02100Z9", "4A023N7"],
            "poa": ["Y", "Y"],
            "gender": "M",
            "is_alive": True,
            "discharge_status": "01",
            "version": "v43.1",
            "submitted_charge_usd": 248000.0,
            "hospital_payment_usd": 53900.0,
            "geo_code": "National",
        },
    },
    {
        "id": "multi-trauma-precedence",
        "label": "MDC 24 Multiple Significant Trauma Precedence",
        "summary": "Distinct trauma body sites route into MDC 24 (DRG 958) ahead of principal MDC.",
        "payload": {
            "diagnoses": ["S42.491B", "D62", "S32.591A"],
            "procedures": ["0PSF04Z"],
            "poa": ["Y", "N", "Y"],
            "gender": "M",
            "is_alive": True,
            "discharge_status": "01",
            "version": "v43.1",
            "submitted_charge_usd": 135000.0,
            "hospital_payment_usd": 29400.0,
            "geo_code": "National",
        },
    },
]


def _error_response(status_code: int, code: str, message: str, details: Any = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "details": details if details is not None else {},
            }
        },
    )


class StreamBodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if (
            scope["method"] in {"GET", "HEAD", "OPTIONS"}
            and content_length is None
            and b"transfer-encoding" not in headers
        ):
            await self.app(scope, receive, send)
            return
        if content_length is not None:
            try:
                if not content_length.isdigit():
                    raise ValueError
                declared_bytes = int(content_length)
            except ValueError:
                response = _error_response(
                    400, "INVALID_CONTENT_LENGTH", "Malformed Content-Length header."
                )
                await response(scope, receive, send)
                return
            if declared_bytes > self.max_bytes:
                await self._too_large()(scope, receive, send)
                return

        buffered = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":
                return
            chunk = message.get("body", b"")
            if len(buffered) + len(chunk) > self.max_bytes:
                await self._too_large()(scope, receive, send)
                return
            buffered.extend(chunk)
            if not message.get("more_body", False):
                break

        body: bytes | None = bytes(buffered)
        del buffered

        async def replay_receive() -> Message:
            nonlocal body
            if body is None:
                return await receive()
            message = {"type": "http.request", "body": body, "more_body": False}
            body = None
            return message

        await self.app(scope, replay_receive, send)

    def _too_large(self) -> JSONResponse:
        return _error_response(
            413,
            "PAYLOAD_TOO_LARGE",
            f"Request body exceeds {self.max_bytes} byte limit.",
            {"max_body_bytes": self.max_bytes},
        )


def create_app(
    *,
    db_path: str | Path | None = None,
    cache_maxsize: int | None = None,
    max_body_bytes: int | None = None,
) -> FastAPI:
    """Create configured FastAPI instance with streamed body limit and strict CORS."""
    resolved_cache_size = (
        cache_maxsize if cache_maxsize is not None else int(os.getenv("DRG_CACHE_MAXSIZE", "4096"))
    )
    resolved_max_bytes = (
        max_body_bytes
        if max_body_bytes is not None
        else int(os.getenv("DRG_MAX_BODY_BYTES", "2097152"))
    )
    if resolved_max_bytes <= 0:
        raise ValueError("The request byte limit must be positive.")
    default_version = os.getenv("DRG_DEFAULT_VERSION", "v43.1")
    base_rate = float(os.getenv("DRG_BASE_RATE_USD", str(DEFAULT_BASE_RATE_USD)))
    cors_raw = os.getenv("DRG_CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173")
    cors_origins = [
        origin.strip() for origin in cors_raw.split(",") if origin.strip() not in {"", "*"}
    ]

    engine_manager = FastDRGAllVers(cache_maxsize=resolved_cache_size)
    # Warm default engine once at app creation for fast first request
    engine_manager.get_engine(default_version)
    db = DRGDatabase(db_path=db_path, base_rate_usd=base_rate)
    auditor = UpcodingAuditor(
        price_lookup=lambda drg, geo: (
            (q := db.lookup_benchmark(drg, geo)).weight,
            q.expected_payment_usd,
        )
    )

    app = FastAPI(
        title="DRG Reimbursement & Upcoding Compliance API",
        version="0.1.0",
        description=(
            "Cached bit-exact MS-DRG grouping engine paired with SQLite WAL CMS "
            "reimbursement benchmarks and counterfactual CC/MCC compliance auditing."
        ),
        responses={
            400: {"model": ErrorEnvelope, "description": "Malformed request"},
            413: {"model": ErrorEnvelope, "description": "Request body too large"},
            422: {"model": ErrorEnvelope, "description": "Request validation failed"},
            500: {"model": ErrorEnvelope, "description": "Internal server error"},
        },
    )
    app.state.engine_manager = engine_manager
    app.state.db = db
    app.state.auditor = auditor

    app.add_middleware(StreamBodySizeLimitMiddleware, max_bytes=resolved_max_bytes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Accept"],
    )

    @app.exception_handler(DRGValidationError)
    async def handle_drg_validation(_req: Request, exc: DRGValidationError) -> JSONResponse:
        return _error_response(
            422,
            exc.code,
            "Request failed MS-DRG domain validation.",
            {"field": exc.field},
        )

    @app.exception_handler(RequestValidationError)
    async def handle_pydantic_validation(
        _req: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = []
        for error in exc.errors():
            location = error["loc"]
            if "poa" in location:
                location = location[: location.index("poa") + 1]
            elif error["type"] == "extra_forbidden":
                location = location[:-1]
            errors.append({"loc": location, "msg": error["msg"], "type": error["type"]})
        return _error_response(
            422,
            "SCHEMA_VALIDATION_ERROR",
            "Request payload failed strict schema validation.",
            {"errors": errors},
        )

    @app.exception_handler(HTTPException)
    async def handle_http_exc(_req: Request, exc: HTTPException) -> JSONResponse:
        return _error_response(
            exc.status_code,
            f"HTTP_{exc.status_code}",
            str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected(_req: Request, _exc: Exception) -> JSONResponse:
        return _error_response(
            500,
            "INTERNAL_ERROR",
            "An internal error occurred while processing the request.",
        )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/v1/meta")
    def get_meta() -> dict[str, Any]:
        counts = db.get_counts()
        return {
            "service": "drg-reimbursement-db",
            "default_version": default_version,
            "upstream_baseline_sha": UPSTREAM_BASELINE_SHA,
            "base_rate_usd": base_rate,
            "max_body_bytes": resolved_max_bytes,
            "supported_versions": engine_manager.supported_versions(),
            "cache": engine_manager.aggregate_cache_stats(),
            "database": counts,
        }

    @app.get("/api/v1/presets")
    def get_presets() -> dict[str, Any]:
        return {"presets": PRESET_ENCOUNTERS}

    @app.post("/api/v1/group", response_model=GroupResponse)
    def group_encounter(payload: GroupRequest) -> GroupResponse:
        target_version = (
            engine_manager.resolve_version_for_date(payload.service_date)
            if payload.service_date
            else (payload.version or default_version)
        )
        engine = engine_manager.get_engine(target_version)

        if payload.include_sensitivity:
            report = auditor.audit_encounter(
                engine,
                payload.diagnoses,
                payload.procedures,
                gender=payload.gender,
                is_alive=payload.is_alive,
                poa=payload.poa,
                discharge_status=payload.discharge_status,
                geo_code=payload.geo_code,
                hospital_payment_usd=payload.hospital_payment_usd,
            )
            grouped = report.baseline_result
            sensitivity_model = SensitivitySummaryModel(
                has_severity_elevation=report.has_severity_elevation,
                baseline_tier=grouped.severity_tier,
                drivers=[
                    SeverityDriverModel(
                        icd_code=d.icd_code,
                        cc_level=d.cc_level,
                        poa_flag=d.poa_flag,
                        counterfactual_drg=d.counterfactual_drg,
                        baseline_drg=d.baseline_drg,
                        delta_weight=d.delta_weight,
                        delta_payment_usd=d.delta_payment_usd,
                        poa_flip_drg=d.poa_flip_drg,
                    )
                    for d in report.drivers
                ],
                poa_exclusions=[
                    PoaExclusionModel(
                        icd_code=p.icd_code,
                        cc_level=p.cc_level,
                        poa_flag=p.poa_flag,
                        excluded_from_drg_elevation=p.excluded_from_drg_elevation,
                        would_elevate_if_poa_y=p.would_elevate_if_poa_y,
                        hypothetical_poa_y_drg=p.hypothetical_poa_y_drg,
                        reason=p.reason,
                    )
                    for p in report.poa_exclusions
                ],
                upcoding_risk_level=report.upcoding_risk_level,
                max_delta_payment_usd=report.max_delta_payment_usd,
            )
        else:
            grouped = engine.group_case(
                payload.diagnoses,
                payload.procedures,
                gender=payload.gender,
                is_alive=payload.is_alive,
                poa=payload.poa,
                discharge_status=payload.discharge_status,
            )
            sensitivity_model = None

        quote = db.lookup_benchmark(
            grouped.drg_code,
            payload.geo_code,
            is_surgical=grouped.is_surgical,
            severity_tier=grouped.severity_tier,
        )
        charge_var = (
            round(payload.submitted_charge_usd - quote.avg_covered_charge_usd, 2)
            if payload.submitted_charge_usd is not None
            else None
        )
        pay_var = (
            round(payload.hospital_payment_usd - quote.expected_payment_usd, 2)
            if payload.hospital_payment_usd is not None
            else None
        )

        if payload.include_upstream_parity:
            up_drg, up_ms = engine.compare_with_upstream(
                grouped.normalized_diagnoses,
                grouped.normalized_procedures,
                gender=payload.gender.upper(),
                is_alive=payload.is_alive,
                poa=list(grouped.normalized_poa) if grouped.normalized_poa else None,
                discharge_status=payload.discharge_status,
            )
            speedup = round(up_ms / grouped.latency_ms, 2) if grouped.latency_ms > 0 else None
            parity_model = UpstreamParityModel(
                checked=True,
                upstream_drg=up_drg,
                exact_match=(up_drg == grouped.drg_code),
                fast_latency_ms=grouped.latency_ms,
                upstream_latency_ms=up_ms,
                speedup_ratio=speedup,
            )
        else:
            parity_model = UpstreamParityModel(
                checked=False,
                upstream_drg=None,
                exact_match=None,
                fast_latency_ms=grouped.latency_ms,
                upstream_latency_ms=None,
                speedup_ratio=None,
            )

        perms_model: list[PermutationModel] | None = None
        if payload.include_permutations:
            sims = engine.simulate_drg_permutations(
                grouped.normalized_diagnoses,
                grouped.normalized_procedures,
                gender=payload.gender.upper(),
                is_alive=payload.is_alive,
                poa=list(grouped.normalized_poa) if grouped.normalized_poa else None,
                discharge_status=payload.discharge_status,
            )
            perms_model = [
                PermutationModel(
                    principal_diagnosis=s["principal_diagnosis"],
                    secondary_diagnoses=list(s["secondary_diagnoses"]),
                    procedures=list(s["procedures"]),
                    drg=str(s["drg"]),
                    drg_title=str(s["drg_title"]),
                    mdc=str(s["mdc"]),
                    matching_drgs=list(s["matching_drgs"]),
                )
                for s in sims
            ]

        return GroupResponse(
            drg_code=grouped.drg_code,
            drg_title=grouped.drg_title,
            mdc_code=grouped.mdc_code,
            mdc_title=grouped.mdc_title,
            version=grouped.version,
            is_surgical=grouped.is_surgical,
            is_medical=grouped.is_medical,
            severity_tier=grouped.severity_tier,
            normalized_diagnoses=list(grouped.normalized_diagnoses),
            normalized_procedures=list(grouped.normalized_procedures),
            normalized_poa=list(grouped.normalized_poa),
            pdx_truncated_from=grouped.pdx_truncated_from,
            unmapped_diagnoses=list(grouped.unmapped_diagnoses),
            unmapped_procedures=list(grouped.unmapped_procedures),
            matching_drgs=list(grouped.matching_drgs),
            cms_benchmark=CmsBenchmarkQuoteModel(
                weight=quote.weight,
                expected_payment_usd=quote.expected_payment_usd,
                avg_covered_charge_usd=quote.avg_covered_charge_usd,
                avg_total_payment_usd=quote.avg_total_payment_usd,
                avg_medicare_payment_usd=quote.avg_medicare_payment_usd,
                geo_code=quote.geo_code,
                benchmark_source=quote.benchmark_source,
                charge_variance_usd=charge_var,
                payment_variance_usd=pay_var,
            ),
            upstream_parity=parity_model,
            sensitivity=sensitivity_model,
            principal_permutations=perms_model,
        )

    @app.post("/api/v1/cases/ingest")
    def ingest_cases(payload: IngestCasesRequest) -> dict[str, Any]:
        raw_cases = [c.model_dump() for c in payload.cases]
        return db.ingest_cases(
            raw_cases,
            engine_manager,
            default_version=default_version,
            run_audit=payload.run_audit,
        )

    @app.get("/api/v1/cases/analytics")
    def get_cases_analytics(
        version: str | None = Query(default=None),
        source_system: str | None = Query(default=None),
        limit: int = Query(default=20, ge=1, le=200),
    ) -> dict[str, Any]:
        return db.get_cohort_analytics(version=version, source_system=source_system, limit=limit)

    @app.get("/api/v1/audit/upcoding")
    def get_upcoding_alerts(
        severity: str | None = Query(default=None),
        alert_type: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        return db.query_upcoding_alerts(severity=severity, alert_type=alert_type, limit=limit)

    @app.post("/api/v1/audit/upcoding")
    def run_encounter_audit(payload: AuditEncounterRequest) -> dict[str, Any]:
        target_version = (
            engine_manager.resolve_version_for_date(payload.service_date)
            if payload.service_date
            else (payload.version or default_version)
        )
        engine = engine_manager.get_engine(target_version)
        report = auditor.audit_encounter(
            engine,
            payload.diagnoses,
            payload.procedures,
            gender=payload.gender,
            is_alive=payload.is_alive,
            poa=payload.poa,
            discharge_status=payload.discharge_status,
            geo_code=payload.geo_code,
            recorded_drg=payload.recorded_drg,
            hospital_payment_usd=payload.hospital_payment_usd,
        )
        redacted_preview = redact_phi_record(
            {
                "patient_ref": payload.patient_ref or "anonymous",
                "notes": payload.notes or "",
                "drg_code": report.baseline_result.drg_code,
            }
        )
        return {
            "drg_code": report.baseline_result.drg_code,
            "drg_title": report.baseline_result.drg_title,
            "mdc_code": report.baseline_result.mdc_code,
            "version": report.baseline_result.version,
            "severity_tier": report.baseline_result.severity_tier,
            "baseline_weight": report.baseline_weight,
            "baseline_expected_payment_usd": report.baseline_expected_payment_usd,
            "has_severity_elevation": report.has_severity_elevation,
            "upcoding_risk_level": report.upcoding_risk_level,
            "max_delta_payment_usd": report.max_delta_payment_usd,
            "drivers": [
                {
                    "icd_code": d.icd_code,
                    "cc_level": d.cc_level,
                    "poa_flag": d.poa_flag,
                    "counterfactual_drg": d.counterfactual_drg,
                    "baseline_drg": d.baseline_drg,
                    "delta_weight": d.delta_weight,
                    "delta_payment_usd": d.delta_payment_usd,
                    "poa_flip_drg": d.poa_flip_drg,
                }
                for d in report.drivers
            ],
            "poa_exclusions": [
                {
                    "icd_code": p.icd_code,
                    "cc_level": p.cc_level,
                    "poa_flag": p.poa_flag,
                    "excluded_from_drg_elevation": p.excluded_from_drg_elevation,
                    "would_elevate_if_poa_y": p.would_elevate_if_poa_y,
                    "hypothetical_poa_y_drg": p.hypothetical_poa_y_drg,
                    "reason": p.reason,
                }
                for p in report.poa_exclusions
            ],
            "alerts": [
                {
                    "alert_type": a.alert_type,
                    "severity": a.severity,
                    "driver_dx": a.driver_dx,
                    "baseline_drg": a.baseline_drg,
                    "counterfactual_drg": a.counterfactual_drg,
                    "delta_payment_usd": a.delta_payment_usd,
                    "detail": a.detail,
                }
                for a in report.alerts
            ],
            "redacted_preview": redacted_preview,
        }

    @app.get("/api/v1/benchmarks")
    def list_benchmarks(
        drg_code: str | None = Query(default=None),
        geo_level: str | None = Query(default=None),
        geo_code: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0, le=MAX_SQLITE_INT),
    ) -> dict[str, Any]:
        return db.query_benchmarks(
            drg_code=drg_code,
            geo_level=geo_level,
            geo_code=geo_code,
            q=q,
            limit=limit,
            offset=offset,
        )

    @app.post("/api/v1/benchmarks")
    def ingest_benchmarks(payload: BenchmarkIngestRequest) -> dict[str, Any]:
        engine = engine_manager.get_engine(default_version)
        rows = [{**row.model_dump(), "source_name": "user_import"} for row in payload.rows]
        return db.ingest_cms_benchmarks(rows, engine=engine)

    return app


app = create_app()


def export_openapi(output_path: str | Path) -> Path:
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    schema = app.openapi()
    dest.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DRG Studio FastAPI tools")
    parser.add_argument(
        "--export-openapi",
        default="",
        help="Write OpenAPI schema JSON to the specified path and exit.",
    )
    args = parser.parse_args()
    if args.export_openapi:
        out = export_openapi(args.export_openapi)
        print(f"Exported OpenAPI schema to {out}")
