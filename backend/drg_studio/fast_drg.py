"""Cached batch-accelerated bit-exact MS-DRG grouping engine.

Preserves 100% MS-DRG / MDC parity with unmodified ``yubin-park/drgpy`` while
eliminating repeated XZ decompression, JSON decoding, per-call string splitting,
and inactive-MDC evaluations via a pre-compiled immutable shared runtime index
and bounded thread-safe LRU cache.
"""

from __future__ import annotations

import re
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from types import MappingProxyType
from typing import Any

from drg_studio import ensure_upstream_on_path

ensure_upstream_on_path()

import drgpy._mdcs0007 as mdcs0007  # noqa: E402
import drgpy._mdcs0811 as mdcs0811  # noqa: E402
import drgpy._mdcs1221 as mdcs1221  # noqa: E402
import drgpy._mdcs2225 as mdcs2225  # noqa: E402
from drgpy._runtime_data import load_runtime_data  # noqa: E402
from drgpy._versions import (  # noqa: E402
    LATEST_VERSION,
    SUPPORTED_VERSIONS,
    DRGVersion,
    get_version,
    get_version_for_date,
)
from drgpy.msdrg import DRGEngine as UpstreamDRGEngine  # noqa: E402

UPSTREAM_BASELINE_SHA = "e70d7a0388ec55b6de40cdebe46f9d9d15361d70"

_DX_CODE_RE = re.compile(r"^[A-Z][0-9A-Z]{2,6}$")
_PR_CODE_RE = re.compile(r"^[A-HJ-NP-Z0-9]{7}$")
_DIGIT_RE = re.compile(r"[0-9]")
_DISCHARGE_STATUS_RE = re.compile(r"^[A-Z0-9]{2}$")
_CANDIDATE_DRG_RE = re.compile(r"(?<!\d)\d{3}(?!\d)")
_VALID_POA_FLAGS = frozenset({"Y", "N", "U", "W", "1"})
HAC_NONPAYABLE_POA_FLAGS = frozenset({"N", "U", "1"})
_LATEST_BUNDLED_END = date(2026, 10, 1)

MDC_TITLES: Mapping[str, str] = MappingProxyType(
    {
        "": "Pre-MDC / Unrelated O.R. Procedures",
        "00": "Pre-MDC (Transplants, Tracheostomy, ECMO)",
        "01": "Diseases and Disorders of the Nervous System",
        "02": "Diseases and Disorders of the Eye",
        "03": "Diseases and Disorders of the Ear, Nose, Mouth and Throat",
        "04": "Diseases and Disorders of the Respiratory System",
        "05": "Diseases and Disorders of the Circulatory System",
        "06": "Diseases and Disorders of the Digestive System",
        "07": "Diseases and Disorders of the Hepatobiliary System and Pancreas",
        "08": "Diseases and Disorders of the Musculoskeletal System and Connective Tissue",
        "09": "Diseases and Disorders of the Skin, Subcutaneous Tissue and Breast",
        "10": "Endocrine, Nutritional and Metabolic Diseases and Disorders",
        "11": "Diseases and Disorders of the Kidney and Urinary Tract",
        "12": "Diseases and Disorders of the Male Reproductive System",
        "13": "Diseases and Disorders of the Female Reproductive System",
        "14": "Pregnancy, Childbirth and the Puerperium",
        "15": "Newborns and Other Neonates with Conditions Originating in Perinatal Period",
        "16": "Diseases and Disorders of Blood, Blood Forming Organs and Immunologic Disorders",
        "17": "Myeloproliferative Diseases and Disorders, Poorly Differentiated Neoplasms",
        "18": "Infectious and Parasitic Diseases, Systemic or Unspecified Sites",
        "19": "Mental Diseases and Disorders",
        "20": "Alcohol/Drug Use or Induced Organic Mental Disorders",
        "21": "Injuries, Poisonings and Toxic Effects of Drugs",
        "22": "Burns",
        "23": "Factors Influencing Health Status and Other Contacts with Health Services",
        "24": "Multiple Significant Trauma",
        "25": "Human Immunodeficiency Virus Infections",
    }
)


class DRGValidationError(ValueError):
    """Explicit python -O-safe validation error for MS-DRG inputs."""

    def __init__(self, code: str, field: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.field = field
        self.message = message


@dataclass(frozen=True, slots=True)
class _CompiledDxEntry:
    pdx_labels: tuple[str, ...]
    sdx_labels: tuple[str, ...]
    is_mdc24_pdx: bool
    trauma24_sites: frozenset[str]
    active_mdcs: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _CompiledPrEntry:
    single_labels: tuple[str, ...]
    multi_rules: tuple[tuple[str, tuple[str, ...], bool], ...]
    orpcs_labels: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _CompiledCCEntry:
    pdx_collection: str
    level_label: str
    level_name: str
    has_hac: bool
    aowa: bool


@dataclass(frozen=True, slots=True)
class CompiledDRGIndex:
    """Process-shared immutable compiled index for a single MS-DRG version."""

    version: str
    major_version: int
    dx_entries: Mapping[str, _CompiledDxEntry]
    pr_entries: Mapping[str, _CompiledPrEntry]
    cc_entries: Mapping[str, _CompiledCCEntry]
    exmap: Mapping[str, frozenset[str]]
    drg_exclusions: Mapping[str, frozenset[str]]
    drgmap: Mapping[str, Mapping[str, Any]]
    orpcsmap: Mapping[str, tuple[str, ...]]
    surgical_rank: Mapping[str, int]
    drg_is_surgical: Mapping[str, bool]
    drg_rank_cache: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class DRGGroupResult:
    """Structured MS-DRG grouping output with audit & latency metadata."""

    drg_code: str
    drg_title: str
    mdc_code: str
    mdc_title: str
    version: str
    is_surgical: bool
    is_medical: bool
    severity_tier: str
    normalized_diagnoses: tuple[str, ...]
    normalized_procedures: tuple[str, ...]
    normalized_poa: tuple[str, ...]
    pdx_truncated_from: str | None
    unmapped_diagnoses: tuple[str, ...]
    unmapped_procedures: tuple[str, ...]
    matching_drgs: tuple[str, ...]
    latency_ms: float
    cache_hit: bool


@lru_cache(maxsize=16384)
def _normalize_dx_cached(code: str) -> str:
    cleaned = code.strip().upper().replace(".", "")
    if not cleaned:
        raise DRGValidationError(
            "EMPTY_DX_CODE",
            "diagnoses",
            "Diagnosis code cannot be empty or whitespace.",
        )
    if not _DX_CODE_RE.match(cleaned) or not _DIGIT_RE.search(cleaned):
        raise DRGValidationError(
            "INVALID_DX_CODE",
            "diagnoses",
            f"Invalid ICD-10-CM diagnosis code format: {code!r}.",
        )
    return cleaned


def normalize_icd10_dx(code: object) -> str:
    """Normalize and validate an ICD-10-CM diagnosis code (strip, upper, dot removal)."""
    if not isinstance(code, str):
        raise DRGValidationError(
            "INVALID_DX_TYPE",
            "diagnoses",
            f"Diagnosis code must be a string, got {type(code).__name__}.",
        )
    return _normalize_dx_cached(code)


@lru_cache(maxsize=16384)
def _normalize_pr_cached(code: str) -> str:
    cleaned = code.strip().upper().replace(".", "")
    if not cleaned:
        raise DRGValidationError(
            "EMPTY_PR_CODE",
            "procedures",
            "Procedure code cannot be empty or whitespace.",
        )
    if not _PR_CODE_RE.match(cleaned) or not _DIGIT_RE.search(cleaned):
        raise DRGValidationError(
            "INVALID_PR_CODE",
            "procedures",
            f"Invalid ICD-10-PCS procedure code format: {code!r}.",
        )
    return cleaned


def normalize_icd10_pr(code: object) -> str:
    """Normalize and validate an ICD-10-PCS procedure code (strip, upper, dot removal)."""
    if not isinstance(code, str):
        raise DRGValidationError(
            "INVALID_PR_TYPE",
            "procedures",
            f"Procedure code must be a string, got {type(code).__name__}.",
        )
    return _normalize_pr_cached(code)


def normalize_gender(gender: object) -> str:
    """Validate and normalize patient sex ('F' or 'M')."""
    if gender == "F" or gender == "M":
        return gender
    if not isinstance(gender, str):
        raise DRGValidationError(
            "INVALID_GENDER",
            "gender",
            "gender must be 'F' or 'M'.",
        )
    cleaned = gender.strip().upper()
    if cleaned not in {"F", "M"}:
        raise DRGValidationError(
            "INVALID_GENDER",
            "gender",
            f"gender must be 'F' or 'M', got {gender!r}.",
        )
    return cleaned


def normalize_discharge_status(status: object) -> str:
    """Validate and normalize two-character discharge status code."""
    if status == "01":
        return "01"
    if not isinstance(status, str):
        raise DRGValidationError(
            "INVALID_DISCHARGE_STATUS",
            "discharge_status",
            "discharge_status must be a 2-character alphanumeric string.",
        )
    cleaned = status.strip().upper()
    if not _DISCHARGE_STATUS_RE.match(cleaned):
        raise DRGValidationError(
            "INVALID_DISCHARGE_STATUS",
            "discharge_status",
            f"discharge_status must be 2 alphanumeric characters, got {status!r}.",
        )
    return cleaned


def normalize_poa_input(
    poa: object,
) -> tuple[str, ...] | dict[str, str] | None:
    """Validate POA indicators supplied as sequence, mapping, or None."""
    if poa is None:
        return None
    if isinstance(poa, Mapping):
        normalized_map: dict[str, str] = {}
        for k, v in poa.items():
            norm_dx = normalize_icd10_dx(k)
            if not isinstance(v, str):
                raise DRGValidationError(
                    "INVALID_POA_FLAG",
                    "poa",
                    f"POA flag for {k!r} must be a string.",
                )
            flag = v.strip().upper()
            if flag not in _VALID_POA_FLAGS:
                raise DRGValidationError(
                    "INVALID_POA_FLAG",
                    "poa",
                    f"Invalid POA indicator {v!r}; expected one of Y, N, U, W, 1.",
                )
            normalized_map[norm_dx] = flag
        return normalized_map
    if isinstance(poa, (list, tuple)):
        normalized_seq: list[str] = []
        for idx, item in enumerate(poa):
            if not isinstance(item, str):
                raise DRGValidationError(
                    "INVALID_POA_FLAG",
                    "poa",
                    f"POA flag at index {idx} must be a string.",
                )
            flag = item.strip().upper()
            if flag not in _VALID_POA_FLAGS:
                raise DRGValidationError(
                    "INVALID_POA_FLAG",
                    "poa",
                    f"Invalid POA indicator {item!r} at index {idx}; expected Y, N, U, W, 1.",
                )
            normalized_seq.append(flag)
        return tuple(normalized_seq)
    raise DRGValidationError(
        "INVALID_POA_TYPE",
        "poa",
        f"poa must be a list, dict, or None, got {type(poa).__name__}.",
    )


def _dedup_preserve(items: Sequence[str]) -> list[str]:
    if len(items) <= 1:
        return list(items)
    return list(dict.fromkeys(items))


def _infer_severity_tier(drg_code: str, desc: str, has_mcc: bool, has_cc: bool) -> str:
    if drg_code == "000":
        return "UNSPECIFIED"
    upper = desc.upper()
    if "WITH CC/MCC" in upper or "W CC/MCC" in upper:
        if has_mcc:
            return "MCC"
        if has_cc:
            return "CC"
        return "CC/MCC"
    if "WITH MCC" in upper or "W MCC" in upper:
        return "MCC"
    if "WITH CC" in upper or "W CC" in upper:
        return "CC"
    if "WITHOUT CC/MCC" in upper or "WITHOUT MCC" in upper or "WITHOUT CC" in upper:
        return "NONE"
    if has_mcc:
        return "MCC"
    if has_cc:
        return "CC"
    return "UNSPECIFIED"


def _compile_index(version_info: DRGVersion) -> CompiledDRGIndex:
    rd = load_runtime_data(version_info.name)

    dx_entries: dict[str, _CompiledDxEntry] = {}
    for dx, labels in rd.dxmap.items():
        pdx_labels = tuple(labels)
        sdx_list: list[str] = []
        sites: set[str] = set()
        active_mdcs: list[int] = []
        is_mdc24_pdx = False

        for lbl in pdx_labels:
            if lbl == "_MDC24_PDX":
                is_mdc24_pdx = True
            elif lbl.startswith("_TRAUMA24_SITE_"):
                sites.add(lbl.removeprefix("_TRAUMA24_SITE_"))
            elif lbl.startswith("_MDC") and len(lbl) == 6 and lbl[4:].isdigit():
                mdc_num = int(lbl[4:])
                if mdc_num != 24 and mdc_num not in active_mdcs:
                    active_mdcs.append(mdc_num)

            if "PDX OR SDX" in lbl or ("PDX" not in lbl and "_MDC" not in lbl):
                sdx_list.append(lbl)

        active_mdcs.sort()
        dx_entries[dx] = _CompiledDxEntry(
            pdx_labels=pdx_labels,
            sdx_labels=tuple(sdx_list),
            is_mdc24_pdx=is_mdc24_pdx,
            trauma24_sites=frozenset(sites),
            active_mdcs=tuple(active_mdcs),
        )

    pr_entries: dict[str, _CompiledPrEntry] = {}
    all_pr_codes = set(rd.prmap.keys()) | set(rd.orpcsmap.keys())
    for pr in all_pr_codes:
        raw_labels = rd.prmap.get(pr, ())
        singles: list[str] = []
        multis: list[tuple[str, tuple[str, ...], bool]] = []
        for lbl in raw_labels:
            tokens = lbl.split("|")
            if len(tokens) > 2:
                x_j = f"{tokens[0]}|{tokens[1]}"
                multis.append((x_j, tuple(tokens[2:]), x_j == "466&467&468|ORPCS"))
            else:
                singles.append(lbl)

        orpcs_list: list[str] = []
        if pr in rd.orpcsmap:
            orpcs_list.append("_ORPCS_UNIQUE")
            for matched_drg in rd.orpcsmap[pr]:
                orpcs_list.append(f"_ORPCS|{matched_drg}")
                orpcs_list.append("_ORPCS_ANY")
            if pr in rd.neoormap:
                orpcs_list.append("_ORPCS_NON_EXTENSIVE")
            else:
                orpcs_list.append("_ORPCS_EXTENSIVE")

        pr_entries[pr] = _CompiledPrEntry(
            single_labels=tuple(singles),
            multi_rules=tuple(multis),
            orpcs_labels=tuple(orpcs_list),
        )

    cc_entries: dict[str, _CompiledCCEntry] = {}
    for dx, info in rd.ccmap.items():
        level = str(info["level"])
        cc_entries[dx] = _CompiledCCEntry(
            pdx_collection=str(info["pdx"]),
            level_label=f"_{level}",
            level_name=level,
            has_hac=info.get("hac") is not None,
            aowa=bool(info["aowa"]),
        )

    exmap = {k: frozenset(v) for k, v in rd.exmap.items()}
    drg_exclusions = {k: frozenset(v) for k, v in rd.drg_exclusions.items()}
    drgmap_ro: dict[str, Mapping[str, Any]] = {
        k: MappingProxyType(dict(v)) for k, v in rd.drgmap.items()
    }
    orpcsmap_ro = {k: tuple(v) for k, v in rd.orpcsmap.items()}

    drg_is_surgical: dict[str, bool] = {}
    drg_rank_cache: dict[str, int] = {}
    for rank_key, rank_val in rd.surgical_rank.items():
        rank_int = int(rank_val)
        drg_rank_cache[str(rank_key)] = rank_int
        drg_rank_cache[str(rank_key).zfill(3)] = rank_int
    for drg_code, meta in rd.drgmap.items():
        drg_is_surgical[drg_code] = bool(meta.get("is_surgical", False))

    return CompiledDRGIndex(
        version=version_info.name,
        major_version=version_info.major,
        dx_entries=MappingProxyType(dx_entries),
        pr_entries=MappingProxyType(pr_entries),
        cc_entries=MappingProxyType(cc_entries),
        exmap=MappingProxyType(exmap),
        drg_exclusions=MappingProxyType(drg_exclusions),
        drgmap=MappingProxyType(drgmap_ro),
        orpcsmap=MappingProxyType(orpcsmap_ro),
        surgical_rank=MappingProxyType(dict(rd.surgical_rank)),
        drg_is_surgical=MappingProxyType(drg_is_surgical),
        drg_rank_cache=MappingProxyType(drg_rank_cache),
    )


_INDEX_LOCK = threading.RLock()
_INDEX_REGISTRY: dict[str, CompiledDRGIndex] = {}
_UPSTREAM_ENGINE_LOCK = threading.RLock()
_UPSTREAM_ENGINE_REGISTRY: dict[str, UpstreamDRGEngine] = {}


def get_compiled_index(version: str | DRGVersion | None = None) -> CompiledDRGIndex:
    """Return process-wide immutable CompiledDRGIndex, loading once per version."""
    v_info = get_version(version)
    with _INDEX_LOCK:
        cached = _INDEX_REGISTRY.get(v_info.name)
        if cached is None:
            cached = _compile_index(v_info)
            _INDEX_REGISTRY[v_info.name] = cached
        return cached


def get_shared_upstream_engine(version: str | None = None) -> UpstreamDRGEngine:
    """Return cached unmodified upstream DRGEngine instance for fast parity checks."""
    v_info = get_version(version)
    with _UPSTREAM_ENGINE_LOCK:
        engine = _UPSTREAM_ENGINE_REGISTRY.get(v_info.name)
        if engine is None:
            engine = UpstreamDRGEngine(version=v_info.name)
            _UPSTREAM_ENGINE_REGISTRY[v_info.name] = engine
        return engine


_MDC_DISPATCH: dict[int, Callable[[dict[str, int], int], list[str]]] = {
    1: lambda x, v: mdcs0007.mdc01(x, v),
    2: lambda x, _v: mdcs0007.mdc02(x),
    3: lambda x, _v: mdcs0007.mdc03(x),
    4: lambda x, v: mdcs0007.mdc04(x, v),
    5: lambda x, v: mdcs0007.mdc05(x, v),
    6: lambda x, v: mdcs0007.mdc06(x, v),
    7: lambda x, _v: mdcs0007.mdc07(x),
    8: lambda x, v: mdcs0811.mdc08(x, v),
    9: lambda x, _v: mdcs0811.mdc09(x),
    10: lambda x, _v: mdcs0811.mdc10(x),
    11: lambda x, _v: mdcs0811.mdc11(x),
    12: lambda x, _v: mdcs1221.mdc12(x),
    13: lambda x, _v: mdcs1221.mdc13(x),
    14: lambda x, v: mdcs1221.mdc14(x, v),
    15: lambda x, _v: mdcs1221.mdc15(x),
    16: lambda x, _v: mdcs1221.mdc16(x),
    17: lambda x, v: mdcs1221.mdc17(x, v),
    18: lambda x, _v: mdcs1221.mdc18(x),
    19: lambda x, _v: mdcs1221.mdc19(x),
    20: lambda x, _v: mdcs1221.mdc20(x),
    21: lambda x, _v: mdcs1221.mdc21(x),
    22: lambda x, _v: mdcs2225.mdc22(x),
    23: lambda x, _v: mdcs2225.mdc23(x),
    25: lambda x, _v: mdcs2225.mdc25(x),
}


@dataclass(frozen=True, slots=True)
class _CachePayload:
    drg_all: tuple[str, ...]
    has_mcc: bool
    has_cc: bool
    pdx_truncated_from: str | None
    unmapped_diagnoses: tuple[str, ...]
    unmapped_procedures: tuple[str, ...]
    resolved_poa: tuple[str, ...]


class FastDRGEngine:
    """High-throughput bit-exact MS-DRG engine with shared index and bounded LRU cache."""

    def __init__(self, version: str | None = None, cache_maxsize: int = 4096) -> None:
        if cache_maxsize < 0:
            raise DRGValidationError(
                "INVALID_CACHE_SIZE",
                "cache_maxsize",
                "cache_maxsize must be >= 0.",
            )
        try:
            self.version_info = get_version(version)
        except ValueError as exc:
            raise DRGValidationError("UNSUPPORTED_VERSION", "version", str(exc)) from exc
        self.version = self.version_info.name
        self._index = get_compiled_index(self.version_info)
        self._cache_maxsize = cache_maxsize
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[tuple[Any, ...], _CachePayload] = OrderedDict()
        self._hits = 0
        self._misses = 0

    def cache_info(self) -> dict[str, int]:
        """Return thread-safe cache hit/miss and occupancy statistics."""
        with self._cache_lock:
            return {
                "hits": self._hits,
                "misses": self._misses,
                "size": len(self._cache),
                "maxsize": self._cache_maxsize,
            }

    def clear_cache(self) -> None:
        """Clear the bounded LRU grouping cache."""
        with self._cache_lock:
            self._cache.clear()
            self._hits = 0
            self._misses = 0

    def get_cc_info(self, dx_code: str, pdx_code: str | None = None) -> dict[str, Any] | None:
        """Return CC/MCC metadata and PDX exclusion flag for a normalized diagnosis code."""
        norm_dx = normalize_icd10_dx(dx_code)
        entry = self._index.cc_entries.get(norm_dx)
        if entry is None:
            return None
        pdx_excluded = False
        if pdx_code is not None:
            norm_pdx = normalize_icd10_dx(pdx_code)
            if norm_pdx not in self._index.dx_entries and len(norm_pdx) > 1:
                norm_pdx = norm_pdx[:-1]
            pdx_excluded = norm_pdx in self._index.exmap.get(entry.pdx_collection, frozenset())
        return {
            "code": norm_dx,
            "level": entry.level_name,
            "has_hac": entry.has_hac,
            "aowa": entry.aowa,
            "pdx_collection": entry.pdx_collection,
            "pdx_excluded": pdx_excluded,
        }

    def get_drg_meta(self, drg_code: str) -> dict[str, Any]:
        """Return CMS DRG title, MDC code/title, and medical/surgical flags."""
        meta = self._index.drgmap.get(drg_code)
        if meta is None:
            return {
                "drg": drg_code,
                "mdc": "",
                "mdc_title": MDC_TITLES[""],
                "is_surgical": False,
                "is_medical": False,
                "desc": "Ungroupable / Unmapped MS-DRG",
            }
        mdc = str(meta.get("mdc", ""))
        return {
            "drg": drg_code,
            "mdc": mdc,
            "mdc_title": MDC_TITLES.get(mdc, f"MDC {mdc}"),
            "is_surgical": bool(meta.get("is_surgical", False)),
            "is_medical": bool(meta.get("is_medical", False)),
            "desc": str(meta.get("desc", "")),
        }

    def _validate_and_normalize_inputs(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str],
        gender: str,
        is_alive: bool,
        poa: object,
        discharge_status: str,
        *,
        allow_empty: bool = False,
    ) -> tuple[
        list[str],
        list[str],
        str,
        bool,
        tuple[str, ...] | dict[str, str] | None,
        str,
    ]:
        if isinstance(dx_lst, (str, bytes)) or not isinstance(dx_lst, Sequence):
            raise DRGValidationError(
                "INVALID_DX_LIST",
                "diagnoses",
                "diagnoses must be a sequence of ICD-10-CM code strings.",
            )
        if isinstance(pr_lst, (str, bytes)) or not isinstance(pr_lst, Sequence):
            raise DRGValidationError(
                "INVALID_PR_LIST",
                "procedures",
                "procedures must be a sequence of ICD-10-PCS code strings.",
            )
        if not isinstance(is_alive, bool):
            raise DRGValidationError(
                "INVALID_IS_ALIVE",
                "is_alive",
                "is_alive must be a boolean.",
            )

        norm_dx = [normalize_icd10_dx(code) for code in dx_lst]
        norm_pr = [normalize_icd10_pr(code) for code in pr_lst]
        if not allow_empty and not norm_dx and not norm_pr:
            raise DRGValidationError(
                "EMPTY_ENCOUNTER",
                "diagnoses",
                "At least one diagnosis or procedure code is required.",
            )
        norm_gender = normalize_gender(gender)
        norm_status = normalize_discharge_status(discharge_status)
        norm_poa = normalize_poa_input(poa)
        diagnoses = _dedup_preserve(norm_dx)
        if isinstance(norm_poa, tuple) and len(diagnoses) != len(norm_dx):
            poa_by_code: dict[str, str] = {}
            for index, code in enumerate(norm_dx):
                poa_by_code.setdefault(code, norm_poa[index] if index < len(norm_poa) else "Y")
            norm_poa = tuple(poa_by_code.values())
        return diagnoses, _dedup_preserve(norm_pr), norm_gender, is_alive, norm_poa, norm_status

    def _evaluate_compiled(
        self,
        feat: dict[str, int],
        active_mdcs: tuple[int, ...],
    ) -> list[str]:
        idx = self._index
        pre_mdc_results = mdcs0007.mdc00(feat)
        major_version = idx.major_version
        mdc_results: list[str] = []
        for mdc_num in active_mdcs:
            fn = _MDC_DISPATCH.get(mdc_num)
            if fn is not None:
                mdc_results.extend(fn(feat, major_version))

        mdc24_results = mdcs2225.mdc24(feat) if feat["_MDC24"] > 0 else []
        if pre_mdc_results:
            priority_results = pre_mdc_results
            remaining_results = mdc24_results + mdc_results
        elif mdc24_results:
            priority_results = mdc24_results
            remaining_results = mdc_results
        else:
            priority_results = mdc_results
            remaining_results = []

        drg_is_surg = idx.drg_is_surgical
        has_related_surgical_result = any(drg_is_surg.get(drg, False) for drg in priority_results)
        excluded_delivery_orpcs = feat["768|WITH ANY ORPCS EXCEPT"] if feat["_MDC14"] > 0 else 0
        has_appendix_f_orpcs = feat["_ORPCS_UNIQUE"] > excluded_delivery_orpcs

        if not pre_mdc_results and not has_related_surgical_result and has_appendix_f_orpcs:
            if feat["_ORPCS_EXTENSIVE"] > 0:
                if feat["_MCC"] > 0:
                    priority_results.insert(0, "981")
                elif feat["_CC"] > 0:
                    priority_results.insert(0, "982")
                else:
                    priority_results.insert(0, "983")
            elif feat["_ORPCS_NON_EXTENSIVE"] > 0:
                if feat["_MCC"] > 0:
                    priority_results.insert(0, "987")
                elif feat["_CC"] > 0:
                    priority_results.insert(0, "988")
                else:
                    priority_results.insert(0, "989")

        rank_cache = idx.drg_rank_cache

        def sort_results(results: list[str]) -> list[str]:
            if len(results) <= 1:
                return results
            unique_results = list(dict.fromkeys(results))
            if len(unique_results) <= 1:
                return unique_results
            indexed_results = list(enumerate(unique_results))
            indexed_results.sort(
                key=lambda item: (
                    0 if drg_is_surg.get(item[1], False) else 1,
                    rank_cache.get(item[1], item[0]),
                    item[0],
                )
            )
            return [drg for _, drg in indexed_results]

        ordered_results = sort_results(priority_results)
        if remaining_results:
            ordered_results.extend(sort_results(remaining_results))
            return list(dict.fromkeys(ordered_results))
        return ordered_results

    def _compute_uncached(
        self,
        dx_dedup: list[str],
        pr_dedup: list[str],
        gender: str,
        is_alive: bool,
        poa: tuple[str, ...] | dict[str, str] | None,
        discharge_status: str,
    ) -> _CachePayload:
        idx = self._index
        dx_entries = idx.dx_entries
        pr_entries = idx.pr_entries
        cc_entries = idx.cc_entries
        exmap = idx.exmap

        feat_items: list[str] = []
        active_mdc_set: set[int] = set()
        pdx_truncated_from: str | None = None
        unmapped_dx: list[str] = []
        unmapped_pr: list[str] = []
        resolved_poa: list[str] = []
        cc_candidates: list[tuple[str, str]] = []

        def get_poa(index: int, dx: str) -> str:
            if poa is None:
                return "Y"
            if isinstance(poa, dict):
                return poa.get(dx, "Y")
            if index < len(poa):
                return poa[index]
            return "Y"

        work_dx = list(dx_dedup)
        if work_dx:
            pdx = work_dx[0]
            if pdx not in dx_entries:
                truncated = pdx[:-1]
                if truncated in dx_entries:
                    pdx_truncated_from = pdx
                pdx = truncated
                work_dx[0] = pdx

            mdc24_principal = False
            mdc24_sites_by_dx: list[frozenset[str]] = []

            for j, dx in enumerate(work_dx):
                is_pdx = j == 0
                poa_flag = get_poa(j, dx)
                resolved_poa.append(poa_flag)
                dx_entry = dx_entries.get(dx)
                if dx_entry is None:
                    unmapped_dx.append(dx_dedup[j] if is_pdx and pdx_truncated_from else dx)
                else:
                    if is_pdx:
                        if dx_entry.is_mdc24_pdx:
                            mdc24_principal = True
                        active_mdc_set.update(dx_entry.active_mdcs)
                        feat_items.extend(dx_entry.pdx_labels)
                    else:
                        feat_items.extend(dx_entry.sdx_labels)
                    if dx_entry.trauma24_sites:
                        mdc24_sites_by_dx.append(dx_entry.trauma24_sites)

                if not is_pdx:
                    cc_entry = cc_entries.get(dx)
                    if cc_entry is not None:
                        excluded_by_pdx = pdx in exmap.get(cc_entry.pdx_collection, frozenset())
                        excluded_by_alive = cc_entry.aowa and not is_alive
                        excluded_by_hac = cc_entry.has_hac and poa_flag in HAC_NONPAYABLE_POA_FLAGS
                        if not (excluded_by_pdx or excluded_by_alive or excluded_by_hac):
                            cc_candidates.append((dx, cc_entry.level_label))

            if (
                mdc24_principal
                and len(mdc24_sites_by_dx) >= 2
                and len(frozenset().union(*mdc24_sites_by_dx)) >= 2
            ):
                feat_items.append("_MDC24")

        if pr_dedup:
            pr_set = frozenset(pr_dedup)
            multi_proc_set: set[str] = set()
            for pr_1 in pr_dedup:
                pr_entry = pr_entries.get(pr_1)
                if pr_entry is None:
                    continue
                for x_j, req_prs, is_466_468 in pr_entry.multi_rules:
                    if all(req in pr_set for req in req_prs):
                        feat_items.append(x_j)
                        if is_466_468:
                            multi_proc_set.add(pr_1)
                            multi_proc_set.update(req_prs)

            for pr in pr_dedup:
                pr_entry = pr_entries.get(pr)
                if pr_entry is None:
                    unmapped_pr.append(pr)
                    continue
                if pr not in multi_proc_set:
                    feat_items.extend(pr_entry.single_labels)
                feat_items.extend(pr_entry.orpcs_labels)

        feat_items.append("_FEMALE" if gender == "F" else "_MALE")
        if is_alive:
            feat_items.append("_ALIVE")
        if len(work_dx) == 1:
            feat_items.append("_NDX1")
        elif len(work_dx) > 1:
            feat_items.append("_NDX2+")
        feat_items.append(f"_STATUS{discharge_status}")

        feat: dict[str, int] = Counter(feat_items)
        if feat["_MDC18"] > 0 and feat["853&854&855|PDX FROM MDC 18 EXCEPT"] == 0:
            feat["853&854&855|PDX"] += 1

        active_mdcs = tuple(sorted(active_mdc_set))
        severity_exclusions: frozenset[str] = frozenset()
        previous_drg: str | None = None
        results: list[str] = []

        for _ in range(3):
            mcc_count = 0
            cc_count = 0
            for dx, lvl_label in cc_candidates:
                if dx not in severity_exclusions:
                    if lvl_label == "_MCC":
                        mcc_count += 1
                    else:
                        cc_count += 1
            feat["_MCC"] = mcc_count
            feat["_CC"] = cc_count

            results = self._evaluate_compiled(feat, active_mdcs)
            selected_drg = results[0] if results else None
            if selected_drg is None or selected_drg == previous_drg:
                break
            previous_drg = selected_drg
            updated_exclusions = idx.drg_exclusions.get(selected_drg, frozenset())
            if updated_exclusions == severity_exclusions:
                break
            severity_exclusions = updated_exclusions

        return _CachePayload(
            drg_all=tuple(results),
            has_mcc=feat["_MCC"] > 0,
            has_cc=feat["_CC"] > 0,
            pdx_truncated_from=pdx_truncated_from,
            unmapped_diagnoses=tuple(unmapped_dx),
            unmapped_procedures=tuple(unmapped_pr),
            resolved_poa=tuple(resolved_poa),
        )

    def _lookup_or_compute(
        self,
        dx_dedup: list[str],
        pr_dedup: list[str],
        gender: str,
        is_alive: bool,
        poa: tuple[str, ...] | dict[str, str] | None,
        discharge_status: str,
    ) -> tuple[_CachePayload, bool, float]:
        t0 = time.perf_counter()
        poa_key: Any
        if poa is None:
            poa_key = None
        elif isinstance(poa, dict):
            poa_key = ("dict", tuple(sorted(poa.items())))
        else:
            poa_key = ("seq", poa)

        cache_key = (
            self.version,
            tuple(dx_dedup),
            tuple(pr_dedup),
            gender,
            is_alive,
            poa_key,
            discharge_status,
        )

        if self._cache_maxsize > 0:
            with self._cache_lock:
                hit = self._cache.get(cache_key)
                if hit is not None:
                    self._cache.move_to_end(cache_key)
                    self._hits += 1
                    elapsed_ms = (time.perf_counter() - t0) * 1000.0
                    return hit, True, elapsed_ms
                self._misses += 1

        payload = self._compute_uncached(
            dx_dedup, pr_dedup, gender, is_alive, poa, discharge_status
        )
        if self._cache_maxsize > 0:
            with self._cache_lock:
                self._cache[cache_key] = payload
                self._cache.move_to_end(cache_key)
                while len(self._cache) > self._cache_maxsize:
                    self._cache.popitem(last=False)

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return payload, False, elapsed_ms

    def get_drg_all(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str],
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
    ) -> list[str]:
        """Return ordered candidate MS-DRGs matching the encounter."""
        if (
            self._cache_maxsize > 0
            and poa is None
            and isinstance(dx_lst, (list, tuple))
            and isinstance(pr_lst, (list, tuple))
            and isinstance(is_alive, bool)
            and isinstance(gender, str)
            and isinstance(discharge_status, str)
        ):
            raw_key = (
                self.version,
                tuple(dx_lst),
                tuple(pr_lst),
                gender,
                is_alive,
                None,
                discharge_status,
            )
            with self._cache_lock:
                hit = self._cache.get(raw_key)
                if hit is not None:
                    self._cache.move_to_end(raw_key)
                    self._hits += 1
                    return list(hit.drg_all)

        norm_dx, norm_pr, norm_gender, alive, norm_poa, norm_status = (
            self._validate_and_normalize_inputs(
                dx_lst, pr_lst, gender, is_alive, poa, discharge_status, allow_empty=True
            )
        )
        payload, _, _ = self._lookup_or_compute(
            norm_dx, norm_pr, norm_gender, alive, norm_poa, norm_status
        )
        return list(payload.drg_all)

    def get_drg(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str],
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
    ) -> str:
        """Return selected MS-DRG string (or '000' if ungroupable)."""
        all_drgs = self.get_drg_all(
            dx_lst,
            pr_lst,
            gender=gender,
            is_alive=is_alive,
            poa=poa,
            discharge_status=discharge_status,
        )
        return all_drgs[0] if all_drgs else "000"

    def group_case(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str] = (),
        *,
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
    ) -> DRGGroupResult:
        """Strictly validate, normalize, group, and enrich an inpatient encounter."""
        norm_dx, norm_pr, norm_gender, alive, norm_poa, norm_status = (
            self._validate_and_normalize_inputs(
                dx_lst, pr_lst, gender, is_alive, poa, discharge_status, allow_empty=False
            )
        )
        payload, cache_hit, elapsed_ms = self._lookup_or_compute(
            norm_dx, norm_pr, norm_gender, alive, norm_poa, norm_status
        )
        drg_code = payload.drg_all[0] if payload.drg_all else "000"
        meta = self.get_drg_meta(drg_code)
        tier = _infer_severity_tier(drg_code, str(meta["desc"]), payload.has_mcc, payload.has_cc)
        return DRGGroupResult(
            drg_code=drg_code,
            drg_title=str(meta["desc"]),
            mdc_code=str(meta["mdc"]),
            mdc_title=str(meta["mdc_title"]),
            version=self.version,
            is_surgical=bool(meta["is_surgical"]),
            is_medical=bool(meta["is_medical"]),
            severity_tier=tier,
            normalized_diagnoses=tuple(norm_dx),
            normalized_procedures=tuple(norm_pr),
            normalized_poa=payload.resolved_poa,
            pdx_truncated_from=payload.pdx_truncated_from,
            unmapped_diagnoses=payload.unmapped_diagnoses,
            unmapped_procedures=payload.unmapped_procedures,
            matching_drgs=payload.drg_all,
            latency_ms=round(elapsed_ms, 4),
            cache_hit=cache_hit,
        )

    def group_batch(
        self,
        cases: Sequence[Mapping[str, Any]],
    ) -> list[DRGGroupResult]:
        """Group a batch of normalized/raw inpatient encounters sequentially through cache."""
        results: list[DRGGroupResult] = []
        for item in cases:
            results.append(
                self.group_case(
                    item.get("diagnoses", ()),
                    item.get("procedures", ()),
                    gender=str(item.get("gender", "F")),
                    is_alive=bool(item.get("is_alive", True)),
                    poa=item.get("poa"),
                    discharge_status=str(item.get("discharge_status", "01")),
                )
            )
        return results

    def get_code_drg_candidates(self, code: str, code_type: str = "diagnosis") -> list[str]:
        """Return DRGs directly referenced by a normalized code's CMS value sets."""
        if code_type not in {"diagnosis", "procedure"}:
            raise DRGValidationError(
                "INVALID_CODE_TYPE",
                "code_type",
                "code_type must be 'diagnosis' or 'procedure'.",
            )
        candidates: set[str] = set()
        if code_type == "diagnosis":
            norm = normalize_icd10_dx(code)
            entry = self._index.dx_entries.get(norm)
            if entry is None and len(norm) > 1:
                entry = self._index.dx_entries.get(norm[:-1])
            labels = entry.pdx_labels if entry is not None else ()
            for lbl in labels:
                prefix = lbl.split("|", 1)[0]
                candidates.update(_CANDIDATE_DRG_RE.findall(prefix))
        else:
            norm = normalize_icd10_pr(code)
            pr_entry = self._index.pr_entries.get(norm)
            if pr_entry is not None:
                for lbl in pr_entry.single_labels:
                    prefix = lbl.split("|", 1)[0]
                    candidates.update(_CANDIDATE_DRG_RE.findall(prefix))
                for x_j, _, _ in pr_entry.multi_rules:
                    prefix = x_j.split("|", 1)[0]
                    candidates.update(_CANDIDATE_DRG_RE.findall(prefix))
            candidates.update(self._index.orpcsmap.get(norm, ()))
        return sorted(candidates, key=int)

    def simulate_drg_permutations(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str],
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
    ) -> list[dict[str, Any]]:
        """Group once for each normalized diagnosis selected as principal diagnosis."""
        diagnoses, procedures, norm_gender, alive, norm_poa, norm_status = (
            self._validate_and_normalize_inputs(
                dx_lst, pr_lst, gender, is_alive, poa, discharge_status, allow_empty=True
            )
        )
        poa_by_code: dict[str, str] | None
        if isinstance(norm_poa, dict) or norm_poa is None:
            poa_by_code = norm_poa
        else:
            poa_by_code = {}
            for index, code in enumerate(diagnoses):
                poa_by_code[code] = norm_poa[index] if index < len(norm_poa) else "Y"

        principal_choices: list[str | None] = list(diagnoses) if diagnoses else [None]
        simulations: list[dict[str, Any]] = []
        for principal in principal_choices:
            if principal is None:
                ordered_diagnoses: list[str] = []
            else:
                ordered_diagnoses = [principal] + [c for c in diagnoses if c != principal]

            if poa_by_code is not None and not isinstance(norm_poa, dict):
                ordered_poa: object = [poa_by_code[c] for c in ordered_diagnoses]
            else:
                ordered_poa = poa_by_code

            matching = self.get_drg_all(
                ordered_diagnoses,
                procedures,
                gender=norm_gender,
                is_alive=alive,
                poa=ordered_poa,
                discharge_status=norm_status,
            )
            selected = matching[0] if matching else "000"
            meta = self.get_drg_meta(selected)
            simulations.append(
                {
                    "principal_diagnosis": principal,
                    "secondary_diagnoses": ordered_diagnoses[1:],
                    "procedures": list(procedures),
                    "drg": selected,
                    "drg_title": meta["desc"],
                    "mdc": meta["mdc"],
                    "matching_drgs": matching,
                }
            )
        return simulations

    def get_possible_drgs(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str],
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
    ) -> list[str]:
        """Return distinct selected MS-DRGs across all principal diagnosis choices."""
        sims = self.simulate_drg_permutations(
            dx_lst,
            pr_lst,
            gender=gender,
            is_alive=is_alive,
            poa=poa,
            discharge_status=discharge_status,
        )
        return sorted({str(s["drg"]) for s in sims}, key=int)

    def compare_with_upstream(
        self,
        dx_lst: Sequence[str],
        pr_lst: Sequence[str],
        gender: str = "F",
        is_alive: bool = True,
        poa: object = None,
        discharge_status: str = "01",
    ) -> tuple[str, float]:
        """Execute unmodified upstream drgpy engine for exact parity verification."""
        upstream = get_shared_upstream_engine(self.version)
        t0 = time.perf_counter()
        upstream_drg = str(
            upstream.get_drg(
                list(dx_lst),
                list(pr_lst),
                gender=gender,
                is_alive=is_alive,
                poa=poa,
                discharge_status=discharge_status,
            )
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return upstream_drg, round(elapsed_ms, 4)


class FastDRGAllVers:
    """Thread-safe date-routed multi-version manager sharing compiled indices."""

    def __init__(self, cache_maxsize: int = 4096) -> None:
        self._cache_maxsize = cache_maxsize
        self._lock = threading.RLock()
        self._engines: dict[str, FastDRGEngine] = {}

    def get_engine(self, version: str | None = None) -> FastDRGEngine:
        try:
            v_info = get_version(version)
        except ValueError as exc:
            raise DRGValidationError("UNSUPPORTED_VERSION", "version", str(exc)) from exc
        with self._lock:
            engine = self._engines.get(v_info.name)
            if engine is None:
                engine = FastDRGEngine(version=v_info.name, cache_maxsize=self._cache_maxsize)
                self._engines[v_info.name] = engine
            return engine

    def resolve_version_for_date(self, service_date: str) -> str:
        try:
            parsed = date.fromisoformat(service_date)
            if parsed.isoformat() != service_date or parsed >= _LATEST_BUNDLED_END:
                raise ValueError("The service date must be ISO YYYY-MM-DD in a bundled version.")
            return str(get_version_for_date(parsed).name)
        except ValueError as exc:
            raise DRGValidationError("UNSUPPORTED_SERVICE_DATE", "service_date", str(exc)) from exc

    def supported_versions(self) -> list[dict[str, str]]:
        return [
            {
                "version": v.name,
                "effective_date": v.effective_date.isoformat(),
                "is_default": str(v.name == LATEST_VERSION.name).lower(),
            }
            for v in SUPPORTED_VERSIONS
        ]

    def aggregate_cache_stats(self) -> dict[str, int]:
        with self._lock:
            hits = 0
            misses = 0
            size = 0
            for eng in self._engines.values():
                stats = eng.cache_info()
                hits += stats["hits"]
                misses += stats["misses"]
                size += stats["size"]
            return {
                "hits": hits,
                "misses": misses,
                "size": size,
                "maxsize": self._cache_maxsize,
            }
