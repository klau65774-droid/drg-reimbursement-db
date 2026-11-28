"""Parity, normalizer, LRU cache, thread-safety, and python -O tests for FastDRGEngine."""

from __future__ import annotations

import concurrent.futures
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any

import pytest
from drg_studio import ensure_upstream_on_path

UPSTREAM_DIR = ensure_upstream_on_path()

import drgpy.msdrg as upstream_msdrg
from drg_studio.fast_drg import (
    DRGValidationError,
    FastDRGAllVers,
    FastDRGEngine,
    normalize_icd10_dx,
    normalize_icd10_pr,
)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_full_upstream_mdc_and_gold_suite_parity() -> None:
    """Verify 100% get_drg & get_drg_all parity across ALL upstream test_mdc* & test_gold_cases."""
    fast_mgr = FastDRGAllVers(cache_maxsize=2048)
    orig_get_drg_all = upstream_msdrg.DRGEngine.get_drg_all
    recorded_calls = 0
    mismatches: list[tuple[str, Any, Any, Any]] = []

    def spy_get_drg_all(
        self: upstream_msdrg.DRGEngine,
        dx_lst: Any,
        pr_lst: Any,
        gender: str = "F",
        is_alive: bool = True,
        poa: Any = None,
        discharge_status: str = "01",
    ) -> list[str]:
        nonlocal recorded_calls
        expected = orig_get_drg_all(self, dx_lst, pr_lst, gender, is_alive, poa, discharge_status)
        if dx_lst or pr_lst:
            recorded_calls += 1
            fast_engine = fast_mgr.get_engine(self.version)
            actual = fast_engine.get_drg_all(
                dx_lst,
                pr_lst,
                gender=gender,
                is_alive=is_alive,
                poa=poa,
                discharge_status=discharge_status,
            )
            if actual != expected:
                mismatches.append((self.version, (dx_lst, pr_lst), expected, actual))
        return list(expected)

    upstream_tests_dir = UPSTREAM_DIR / "tests"
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    for test_file in sorted(upstream_tests_dir.glob("test_*.py")):
        if test_file.name in {"test_runtime_data.py", "test_misc.py"}:
            continue
        suite.addTests(
            loader.discover(
                start_dir=str(upstream_tests_dir),
                pattern=test_file.name,
                top_level_dir=str(UPSTREAM_DIR),
            )
        )

    upstream_msdrg.DRGEngine.get_drg_all = spy_get_drg_all
    try:
        runner = unittest.TextTestRunner(verbosity=0)
        result = runner.run(suite)
    finally:
        upstream_msdrg.DRGEngine.get_drg_all = orig_get_drg_all

    assert result.wasSuccessful(), f"Upstream test runner failed: {result.failures} {result.errors}"
    assert recorded_calls >= 200
    assert mismatches == []


def test_code_normalizer_and_strict_validation() -> None:
    assert normalize_icd10_dx(" m17.11 ") == "M1711"
    assert normalize_icd10_dx("i21.a1") == "I21A1"
    assert normalize_icd10_pr(" 0src0j9 ") == "0SRC0J9"

    engine = FastDRGEngine("v43.1")
    dotted = engine.group_case([" m17.11 ", "a41.9"], ["0src0j9"], poa=["y", "y"])
    clean = engine.group_case(["M1711", "A419"], ["0SRC0J9"], poa=["Y", "Y"])
    assert dotted.drg_code == clean.drg_code == "469"

    for bad_dx in ("", "   ", "INVALID", "123", "A1", "BAD!CODE"):
        with pytest.raises(DRGValidationError):
            engine.group_case([bad_dx], [])

    for bad_pr in ("", "0SRC", "INVALID", "0SRC0I9", "0SRC0O9"):
        with pytest.raises(DRGValidationError):
            engine.group_case(["M17.11"], [bad_pr])

    with pytest.raises(DRGValidationError):
        engine.group_case([], [])
    with pytest.raises(DRGValidationError):
        engine.group_case(["M17.11"], [], gender="X")
    with pytest.raises(DRGValidationError):
        engine.group_case(["M17.11"], [], poa=["Z"])
    with pytest.raises(DRGValidationError):
        engine.group_case(["M17.11"], [], discharge_status="1")


@pytest.mark.parametrize(
    ("flag", "expected"),
    [("N", "281"), ("U", "281"), ("1", "281"), ("W", "280"), ("Y", "280")],
)
def test_hac_flag_remains_aligned_after_duplicate_diagnosis(flag: str, expected: str) -> None:
    engine = FastDRGEngine(version="v43.1")
    result = engine.group_case(
        ["I21.A1", "I21A1", "E08.00", "D62"], poa=["Y", "Y", flag, "Y"], gender="M"
    )
    assert result.normalized_poa == ("Y", flag, "Y")
    assert result.drg_code == expected


def test_python_optimize_flag_preserves_validation() -> None:
    proc = subprocess.run(
        [
            sys.executable,
            "-O",
            "-c",
            (
                "import sys\n"
                "sys.path.insert(0, r'backend')\n"
                "from drg_studio.fast_drg import FastDRGEngine, DRGValidationError\n"
                "eng = FastDRGEngine('v43.1')\n"
                "try:\n"
                "  eng.group_case(['BAD!'], [])\n"
                "  raise SystemExit(1)\n"
                "except DRGValidationError:\n"
                "  raise SystemExit(0)"
            ),
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_lru_cache_eviction_and_thread_safety() -> None:
    engine = FastDRGEngine("v43.1", cache_maxsize=2)
    r1 = engine.group_case(["M17.11"], ["0SRC0J9"])
    assert r1.cache_hit is False
    r1_hit = engine.group_case(["M17.11"], ["0SRC0J9"])
    assert r1_hit.cache_hit is True
    assert r1_hit.drg_code == "470"

    engine.group_case(["M17.11", "A41.9"], ["0SRC0J9"])
    engine.group_case(["I48.20"], [])
    stats = engine.cache_info()
    assert stats["size"] == 2
    assert stats["hits"] == 1
    assert stats["misses"] == 3

    def _worker(idx: int) -> str:
        cases = [
            (["M17.11", "A41.9"], ["0SRC0J9"]),
            (["I21.4", "R57.0"], ["02100Z9", "4A023N7"]),
            (["I26.99", "J96.01"], []),
        ]
        dx, pr = cases[idx % len(cases)]
        return engine.group_case(dx, pr).drg_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_worker, range(60)))
    assert len(results) == 60
    assert results[0] == "469"
    assert results[1] == "233"
    assert results[2] == "175"


def test_simulation_and_pdx_truncation_metadata() -> None:
    engine = FastDRGEngine("v43.1")
    sims = engine.simulate_drg_permutations(["I46.9", "A02.1"], ["B2151ZZ"])
    assert [(s["principal_diagnosis"], s["drg"]) for s in sims] == [
        ("I469", "286"),
        ("A021", "871"),
    ]
    assert engine.get_possible_drgs(["I46.9", "A02.1"], ["B2151ZZ"]) == ["286", "871"]
    assert engine.get_code_drg_candidates("A41.9", "diagnosis") == [
        "793",
        "870",
        "871",
        "872",
        "974",
        "975",
        "976",
    ]
