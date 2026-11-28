"""FastAPI endpoint, strict validation, streamed 413 DoS, CORS, and OpenAPI parity tests."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from drg_studio.api import create_app
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_openapi_matches_committed_snapshot(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "openapi.sqlite3")
    committed = json.loads(
        (REPO_ROOT / "backend" / "docs" / "openapi.json").read_text(encoding="utf-8")
    )
    assert app.openapi() == committed


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_api_end_to_end_and_security_bounds(tmp_path: Path, anyio_backend: str) -> None:
    app = create_app(db_path=tmp_path / "api_e2e.sqlite3", max_body_bytes=8192)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        r_health = await client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json() == {"status": "ok"}

        r_meta = await client.get("/api/v1/meta")
        assert r_meta.status_code == 200
        assert r_meta.json()["default_version"] == "v43.1"

        r_presets = await client.get("/api/v1/presets")
        assert r_presets.status_code == 200
        assert len(r_presets.json()["presets"]) >= 4

        # Group with dotted ICD codes, upstream parity, and CC/MCC sensitivity
        r_group = await client.post(
            "/api/v1/group",
            json={
                "diagnoses": ["M17.11", "A41.9", "I10"],
                "procedures": ["0SRC0J9"],
                "poa": ["Y", "Y", "Y"],
                "gender": "F",
                "submitted_charge_usd": 94500.0,
                "hospital_payment_usd": 24800.0,
                "include_permutations": True,
            },
        )
        assert r_group.status_code == 200
        body = r_group.json()
        assert body["drg_code"] == "469"
        assert body["upstream_parity"]["exact_match"] is True
        assert body["sensitivity"]["drivers"][0]["icd_code"] == "A419"
        assert len(body["principal_permutations"]) == 3

        # Ingest + Analytics + Upcoding Alerts + Benchmarks
        r_ingest = await client.post(
            "/api/v1/cases/ingest",
            json={
                "cases": [
                    {
                        "encounter_key": "API-ENC-01",
                        "patient_ref": "P-991",
                        "diagnoses": ["M17.11", "A41.9"],
                        "procedures": ["0SRC0J9"],
                        "poa": ["Y", "Y"],
                        "gender": "F",
                        "submitted_charge_usd": 98000.0,
                        "hospital_payment_usd": 26500.0,
                        "notes": "Patient Name: Test Person SSN: 123-45-6789",
                    }
                ]
            },
        )
        assert r_ingest.status_code == 200
        assert r_ingest.json()["ingested_count"] == 1
        assert "[REDACTED_SSN]" in r_ingest.json()["sample_redacted_records"][0]["redacted_notes"]

        r_analytics = await client.get("/api/v1/cases/analytics")
        assert r_analytics.status_code == 200
        assert r_analytics.json()["total_cases"] == 1
        assert r_analytics.json()["cmi"] > 2.0

        r_audit_get = await client.get("/api/v1/audit/upcoding")
        assert r_audit_get.status_code == 200
        assert r_audit_get.json()["total_alerts"] >= 1

        r_audit_post = await client.post(
            "/api/v1/audit/upcoding",
            json={
                "diagnoses": ["I21.A1", "E08.00", "D62"],
                "procedures": [],
                "poa": ["Y", "N", "Y"],
                "gender": "M",
                "recorded_drg": "280",
                "patient_ref": "PAT-X",
                "notes": "DOB: 1960-01-10",
            },
        )
        assert r_audit_post.status_code == 200
        assert len(r_audit_post.json()["poa_exclusions"]) == 1
        assert "[REDACTED_DATE]" in r_audit_post.json()["redacted_preview"]["notes"]

        r_bench_post = await client.post(
            "/api/v1/benchmarks",
            json={
                "rows": [
                    {
                        "DRG_Cd": "469",
                        "Rndrng_Prvdr_Geo_Lvl": "State",
                        "Rndrng_Prvdr_Geo_Cd": "NY",
                        "Rndrng_Prvdr_Geo_Desc": "New York",
                        "DRG_Desc": "Major Hip and Knee Joint Replacement with MCC",
                        "Tot_Dschrgs": 1500,
                        "Avg_Submtd_Cvrd_Chrg": 115000.0,
                        "Avg_Tot_Pymt_Amt": 25500.0,
                        "Avg_Mdcr_Pymt_Amt": 22300.0,
                    }
                ]
            },
        )
        assert r_bench_post.status_code == 200
        r_bench_get = await client.get("/api/v1/benchmarks", params={"geo_code": "NY"})
        assert r_bench_get.status_code == 200
        assert r_bench_get.json()["items"][0]["geo_code"] == "NY"

        # Strict extra="forbid" -> 422
        r_extra = await client.post(
            "/api/v1/group",
            json={"diagnoses": ["M17.11"], "bogus_key": True},
        )
        assert r_extra.status_code == 422

        # Streamed pre-JSON 413 payload limit
        big_body = json.dumps({"diagnoses": ["M17.11"] * 1200}).encode("utf-8")
        r_big = await client.post(
            "/api/v1/group",
            content=big_body,
            headers={"Content-Type": "application/json"},
        )
        assert r_big.status_code == 413

        # CORS exact allowlist check
        r_cors_ok = await client.options(
            "/api/v1/meta",
            headers={
                "Origin": "http://127.0.0.1:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert r_cors_ok.headers.get("access-control-allow-origin") == "http://127.0.0.1:5173"

        r_cors_bad = await client.options(
            "/api/v1/meta",
            headers={
                "Origin": "https://evil.example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert "access-control-allow-origin" not in r_cors_bad.headers


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_error_privacy_and_streamed_request_limit(
    tmp_path: Path, anyio_backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DRG_CORS_ORIGINS", "*,http://localhost:5173")
    app = create_app(db_path=tmp_path / "limits.sqlite3", max_body_bytes=2048)

    async def parts() -> AsyncIterator[bytes]:
        for _ in range(3):
            yield b" " * 1024

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        marker = "private-example-input"
        invalid = await client.post(
            "/api/v1/group", json={"diagnoses": ["I10"], "poa": {marker: {"note": marker}}}
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "SCHEMA_VALIDATION_ERROR"
        assert marker not in invalid.text
        assert all("input" not in error for error in invalid.json()["error"]["details"]["errors"])
        malformed = await client.post(
            "/api/v1/group", content="{", headers={"Content-Type": "application/json"}
        )
        assert malformed.status_code == 422
        too_large = await client.post(
            "/api/v1/group", content=parts(), headers={"Origin": "http://localhost:5173"}
        )
        assert too_large.status_code == 413
        assert too_large.headers["access-control-allow-origin"] == "http://localhost:5173"
        refused_origin = await client.get("/health", headers={"Origin": "https://example.com"})
        assert "access-control-allow-origin" not in refused_origin.headers
        assert (await client.get("/api/v1/benchmarks", params={"offset": 2**63})).status_code == 422
