import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Check,
  Copy,
  Database,
  Moon,
  RefreshCw,
  ShieldAlert,
  Sun,
} from "lucide-react";
import { DisclosurePanel } from "./components/DisclosurePanel";
import { TabNavigation, type TabDefinition } from "./components/TabNavigation";
import { useAnimatedNumber } from "./hooks/useAnimatedNumber";
import type {
  AuditEncounterResponse,
  BenchmarksListResponse,
  CohortAnalyticsResponse,
  GroupResponse,
  MetaResponse,
  PresetItem,
  StoredAlertsResponse,
} from "./types";

type ActiveTab = "grouper" | "audit" | "cohort" | "benchmarks";
type ThemeMode = "light" | "dark";

const TABS: TabDefinition<ActiveTab>[] = [
  { id: "grouper", label: "MS-DRG Grouper", icon: <Activity size={15} /> },
  { id: "audit", label: "Upcoding Audit", icon: <ShieldAlert size={15} /> },
  { id: "cohort", label: "Cohort CMI", icon: <BarChart3 size={15} /> },
  { id: "benchmarks", label: "CMS Benchmarks", icon: <Database size={15} /> },
];

const DEFAULT_SAMPLE_COHORT = [
  {
    encounter_key: "DEMO-HADM-20001",
    patient_ref: "10001",
    diagnoses: ["M17.11", "A41.9", "I10"],
    procedures: ["0SRC0J9"],
    poa: ["Y", "Y", "Y"],
    gender: "F",
    is_alive: true,
    discharge_status: "01",
    recorded_drg: "469",
    submitted_charge_usd: 96200,
    hospital_payment_usd: 24100,
    geo_code: "National",
    source_system: "console_sample",
    notes: "Patient Name: Demo Subject One DOB: 1954-06-11",
  },
  {
    encounter_key: "DEMO-HADM-20002",
    patient_ref: "10002",
    diagnoses: ["I21.A1", "E08.00", "D62"],
    procedures: [],
    poa: ["Y", "N", "Y"],
    gender: "M",
    is_alive: true,
    discharge_status: "01",
    recorded_drg: "280",
    submitted_charge_usd: 52400,
    hospital_payment_usd: 14900,
    geo_code: "National",
    source_system: "console_sample",
    notes: "MRN: MRN1000299 HAC POA=N validation probe",
  },
  {
    encounter_key: "DEMO-HADM-20003",
    patient_ref: "10003",
    diagnoses: ["I21.4", "R57.0"],
    procedures: ["02100Z9", "4A023N7"],
    poa: ["Y", "Y"],
    gender: "M",
    is_alive: true,
    discharge_status: "01",
    recorded_drg: "233",
    submitted_charge_usd: 241500,
    hospital_payment_usd: 54600,
    geo_code: "National",
    source_system: "console_sample",
  },
  {
    encounter_key: "DEMO-HADM-20004",
    patient_ref: "10004",
    diagnoses: ["C34.11", "A02.1"],
    procedures: ["0BTC4ZZ"],
    poa: ["Y", "Y"],
    gender: "F",
    is_alive: true,
    discharge_status: "01",
    recorded_drg: "163",
    submitted_charge_usd: 144000,
    hospital_payment_usd: 35200,
    geo_code: "National",
    source_system: "console_sample",
  },
  {
    encounter_key: "DEMO-HADM-20005",
    patient_ref: "10005",
    diagnoses: ["S42.491B", "D62", "S32.591A"],
    procedures: ["0PSF04Z"],
    poa: ["Y", "N", "Y"],
    gender: "M",
    is_alive: true,
    discharge_status: "01",
    recorded_drg: "958",
    submitted_charge_usd: 131000,
    hospital_payment_usd: 29800,
    geo_code: "National",
    source_system: "console_sample",
  },
  {
    encounter_key: "DEMO-HADM-20006",
    patient_ref: "10006",
    diagnoses: ["I26.99", "J96.01"],
    procedures: [],
    poa: ["Y", "Y"],
    gender: "F",
    is_alive: true,
    discharge_status: "01",
    recorded_drg: "175",
    submitted_charge_usd: 45100,
    hospital_payment_usd: 11200,
    geo_code: "National",
    source_system: "console_sample",
  },
];

function parseCodes(raw: string): string[] {
  return raw
    .split(/[,\s;\n]+/)
    .map((part) => part.trim())
    .filter(Boolean);
}

function formatUsd(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return "—";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: 0,
  }).format(val);
}

async function parseErrorMessage(res: Response): Promise<string> {
  try {
    const json = (await res.json()) as {
      error?: { message?: string; code?: string };
      detail?: string;
    };
    return json.error?.message ?? json.detail ?? `Request failed (${res.status})`;
  } catch {
    return `Request failed (${res.status})`;
  }
}

export function App() {
  const [theme, setTheme] = useState<ThemeMode>(() => {
    const attr = document.documentElement.dataset.theme;
    return attr === "light" ? "light" : "dark";
  });
  const [activeTab, setActiveTab] = useState<ActiveTab>("grouper");
  const [meta, setMeta] = useState<MetaResponse | null>(null);
  const [presets, setPresets] = useState<PresetItem[]>([]);
  const [selectedPresetId, setSelectedPresetId] = useState<string>("hip-mcc-elevation");

  // Grouper inputs (System decides sane defaults immediately)
  const [dxInput, setDxInput] = useState<string>("M17.11, A41.9, I10");
  const [prInput, setPrInput] = useState<string>("0SRC0J9");
  const [poaList, setPoaList] = useState<string[]>(["Y", "Y", "Y"]);
  const [gender, setGender] = useState<"F" | "M">("F");
  const [version, setVersion] = useState<string>("v43.1");
  const [isAlive, setIsAlive] = useState<boolean>(true);
  const [dischargeStatus, setDischargeStatus] = useState<string>("01");
  const [submittedCharge, setSubmittedCharge] = useState<string>("94500");
  const [hospitalPayment, setHospitalPayment] = useState<string>("24800");
  const [geoCode, setGeoCode] = useState<string>("National");
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false);
  const [permutationsOpen, setPermutationsOpen] = useState<boolean>(false);
  const [confirmReset, setConfirmReset] = useState<boolean>(false);

  const [groupResult, setGroupResult] = useState<GroupResponse | null>(null);
  const [groupLoading, setGroupLoading] = useState<boolean>(false);
  const [groupError, setGroupError] = useState<string | null>(null);
  const [copiedSummary, setCopiedSummary] = useState<boolean>(false);

  // Upcoding Audit Tab State
  const [recordedDrgInput, setRecordedDrgInput] = useState<string>("280");
  const [phiNotesInput, setPhiNotesInput] = useState<string>(
    "Patient Name: Example Patient | MRN: DEMO-RECORD | Secondary E08.00 POA=N",
  );
  const [auditResult, setAuditResult] = useState<AuditEncounterResponse | null>(null);
  const [storedAlerts, setStoredAlerts] = useState<StoredAlertsResponse | null>(null);
  const [auditLoading, setAuditLoading] = useState<boolean>(false);
  const [auditError, setAuditError] = useState<string | null>(null);

  // Cohort CMI Tab State
  const [analytics, setAnalytics] = useState<CohortAnalyticsResponse | null>(null);
  const [cohortLoading, setCohortLoading] = useState<boolean>(false);
  const [cohortNotice, setCohortNotice] = useState<string | null>(null);
  const [cohortError, setCohortError] = useState<string | null>(null);

  // Benchmarks Tab State
  const [benchmarks, setBenchmarks] = useState<BenchmarksListResponse | null>(null);
  const [benchQuery, setBenchQuery] = useState<string>("");
  const [benchGeoLevel, setBenchGeoLevel] = useState<string>("");
  const [benchLoading, setBenchLoading] = useState<boolean>(false);
  const [benchError, setBenchError] = useState<string | null>(null);

  const groupAbortRef = useRef<AbortController | null>(null);
  const debounceRef = useRef<number | null>(null);

  // Theme sync
  const toggleTheme = () => {
    const next: ThemeMode = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.dataset.theme = next;
    document.documentElement.style.colorScheme = next;
    try {
      localStorage.setItem("drg-studio-theme", next);
    } catch {
      // ignore storage errors
    }
  };

  // Escape also closes disclosures when focus has moved to a different control.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setGroupError(null);
        setAuditError(null);
        setCohortError(null);
        setBenchError(null);
        setConfirmReset(false);
        setAdvancedOpen(false);
        setPermutationsOpen(false);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const dxCodes = useMemo(() => parseCodes(dxInput), [dxInput]);
  const prCodes = useMemo(() => parseCodes(prInput), [prInput]);

  // Keep POA aligned with diagnoses count
  const alignedPoa = useMemo(
    () => dxCodes.map((_, i) => poaList[i] ?? "Y"),
    [dxCodes, poaList],
  );

  const runGroup = useCallback(
    async (override?: {
      dx?: string[];
      pr?: string[];
      poa?: string[];
      g?: "F" | "M";
      ver?: string;
      alive?: boolean;
      ds?: string;
      charge?: string;
      pay?: string;
      geo?: string;
    }) => {
      groupAbortRef.current?.abort();
      const ctrl = new AbortController();
      groupAbortRef.current = ctrl;

      const dxs = override?.dx ?? dxCodes;
      const prs = override?.pr ?? prCodes;
      const poas = override?.poa ?? alignedPoa;
      const gVal = override?.g ?? gender;
      const verVal = override?.ver ?? version;
      const aliveVal = override?.alive ?? isAlive;
      const dsVal = override?.ds ?? dischargeStatus;
      const chgRaw = override?.charge ?? submittedCharge;
      const payRaw = override?.pay ?? hospitalPayment;
      const geoVal = override?.geo ?? geoCode;

      if (dxs.length === 0 && prs.length === 0) {
        setGroupError("Enter at least one ICD-10-CM diagnosis or ICD-10-PCS procedure code.");
        return;
      }

      setGroupLoading(true);
      setGroupError(null);
      try {
        const res = await fetch("/api/v1/group", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          signal: ctrl.signal,
          body: JSON.stringify({
            diagnoses: dxs,
            procedures: prs,
            poa: poas,
            gender: gVal,
            is_alive: aliveVal,
            discharge_status: dsVal,
            version: verVal,
            submitted_charge_usd: chgRaw ? Number(chgRaw) : null,
            hospital_payment_usd: payRaw ? Number(payRaw) : null,
            geo_code: geoVal || "National",
            include_sensitivity: true,
            include_upstream_parity: true,
            include_permutations: true,
          }),
        });
        if (!res.ok) {
          setGroupError(await parseErrorMessage(res));
          return;
        }
        const data = (await res.json()) as GroupResponse;
        setGroupResult(data);
      } catch (err) {
        if ((err as Error).name !== "AbortError") {
          setGroupError("Unable to reach grouping API. Verify backend server is running.");
        }
      } finally {
        if (groupAbortRef.current === ctrl) {
          setGroupLoading(false);
        }
      }
    },
    [
      alignedPoa,
      dischargeStatus,
      dxCodes,
      gender,
      geoCode,
      hospitalPayment,
      isAlive,
      prCodes,
      submittedCharge,
      version,
    ],
  );

  // Initial load: fetch meta + presets + auto-run initial grouping
  useEffect(() => {
    void (async () => {
      try {
        const [mRes, pRes] = await Promise.all([
          fetch("/api/v1/meta"),
          fetch("/api/v1/presets"),
        ]);
        if (mRes.ok) setMeta((await mRes.json()) as MetaResponse);
        if (pRes.ok) {
          const pData = (await pRes.json()) as { presets: PresetItem[] };
          setPresets(pData.presets);
        }
      } catch {
        // non-blocking metadata load
      }
    })();
    void runGroup();
    return () => {
      groupAbortRef.current?.abort();
      if (debounceRef.current) window.clearTimeout(debounceRef.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Debounced auto-execution when user edits diagnoses/procedures/POA
  const scheduleGroup = (nextDx: string, nextPr: string, nextPoa?: string[]) => {
    setGroupError(null);
    if (debounceRef.current) window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => {
      const parsedDx = parseCodes(nextDx);
      const parsedPr = parseCodes(nextPr);
      const poas = parsedDx.map((_, i) => (nextPoa ?? poaList)[i] ?? "Y");
      void runGroup({ dx: parsedDx, pr: parsedPr, poa: poas });
    }, 280);
  };

  const applyPreset = (preset: PresetItem) => {
    setSelectedPresetId(preset.id);
    const nextDxList = preset.payload.diagnoses ?? [];
    const nextPrList = preset.payload.procedures ?? [];
    const nextPoa = Array.isArray(preset.payload.poa)
      ? preset.payload.poa
      : nextDxList.map(() => "Y");
    const nextGender = (preset.payload.gender as "F" | "M") ?? "F";
    const nextVer = preset.payload.version ?? "v43.1";
    const nextCharge =
      preset.payload.submitted_charge_usd !== undefined &&
      preset.payload.submitted_charge_usd !== null
        ? String(preset.payload.submitted_charge_usd)
        : "";
    const nextPay =
      preset.payload.hospital_payment_usd !== undefined &&
      preset.payload.hospital_payment_usd !== null
        ? String(preset.payload.hospital_payment_usd)
        : "";

    setDxInput(nextDxList.join(", "));
    setPrInput(nextPrList.join(", "));
    setPoaList(nextPoa);
    setGender(nextGender);
    setVersion(nextVer);
    setSubmittedCharge(nextCharge);
    setHospitalPayment(nextPay);
    setConfirmReset(false);

    void runGroup({
      dx: nextDxList,
      pr: nextPrList,
      poa: nextPoa,
      g: nextGender,
      ver: nextVer,
      charge: nextCharge,
      pay: nextPay,
    });
  };

  const cyclePoa = (idx: number) => {
    const order = ["Y", "N", "U"];
    const curr = alignedPoa[idx] ?? "Y";
    const next = order[(order.indexOf(curr) + 1) % order.length];
    const updated = [...alignedPoa];
    updated[idx] = next;
    setPoaList(updated);
    void runGroup({ poa: updated });
  };

  const handleCopySummary = async () => {
    if (!groupResult) return;
    const summary = [
      `MS-DRG ${groupResult.drg_code} (${groupResult.version}) — ${groupResult.drg_title}`,
      `MDC ${groupResult.mdc_code || "Pre-MDC"} | Weight ${groupResult.cms_benchmark.weight.toFixed(4)} | CMS Expected ${formatUsd(groupResult.cms_benchmark.expected_payment_usd)}`,
      `Upstream Parity: ${groupResult.upstream_parity.exact_match ? "EXACT MATCH" : "MISMATCH"} (${groupResult.upstream_parity.fast_latency_ms} ms)`,
    ].join("\n");
    try {
      await navigator.clipboard.writeText(summary);
      setCopiedSummary(true);
      window.setTimeout(() => setCopiedSummary(false), 1600);
    } catch {
      // ignore clipboard errors in headless tests
    }
  };

  const handleResetConfirm = () => {
    if (!confirmReset) {
      setConfirmReset(true);
      return;
    }
    setConfirmReset(false);
    const first = presets[0];
    if (first) applyPreset(first);
  };

  // Audit Tab Loader
  const runCounterfactualAudit = useCallback(async () => {
    setAuditLoading(true);
    setAuditError(null);
    try {
      const [postRes, getRes] = await Promise.all([
        fetch("/api/v1/audit/upcoding", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            diagnoses: dxCodes,
            procedures: prCodes,
            poa: alignedPoa,
            gender,
            is_alive: isAlive,
            discharge_status: dischargeStatus,
            version,
            recorded_drg: recordedDrgInput.trim() || null,
            hospital_payment_usd: hospitalPayment ? Number(hospitalPayment) : null,
            geo_code: geoCode || "National",
            patient_ref: "CONSOLE-PATIENT-01",
            notes: phiNotesInput,
          }),
        }),
        fetch("/api/v1/audit/upcoding?limit=25"),
      ]);
      if (!postRes.ok) {
        setAuditError(await parseErrorMessage(postRes));
      } else {
        setAuditResult((await postRes.json()) as AuditEncounterResponse);
      }
      if (getRes.ok) {
        setStoredAlerts((await getRes.json()) as StoredAlertsResponse);
      }
    } catch {
      setAuditError("Failed to execute counterfactual compliance audit.");
    } finally {
      setAuditLoading(false);
    }
  }, [
    alignedPoa,
    dischargeStatus,
    dxCodes,
    gender,
    geoCode,
    hospitalPayment,
    isAlive,
    phiNotesInput,
    prCodes,
    recordedDrgInput,
    version,
  ]);

  // Cohort CMI Loader
  const loadCohortAnalytics = useCallback(async () => {
    setCohortLoading(true);
    setCohortError(null);
    try {
      const res = await fetch("/api/v1/cases/analytics");
      if (!res.ok) {
        setCohortError(await parseErrorMessage(res));
        return;
      }
      setAnalytics((await res.json()) as CohortAnalyticsResponse);
    } catch {
      setCohortError("Failed to fetch cohort analytics.");
    } finally {
      setCohortLoading(false);
    }
  }, []);

  const ingestSampleCohort = async () => {
    setCohortLoading(true);
    setCohortError(null);
    setCohortNotice(null);
    try {
      const res = await fetch("/api/v1/cases/ingest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cases: DEFAULT_SAMPLE_COHORT, run_audit: true }),
      });
      if (!res.ok) {
        setCohortError(await parseErrorMessage(res));
        return;
      }
      const data = (await res.json()) as {
        ingested_count: number;
        updated_count: number;
        alerts_generated: number;
        cmi: number;
      };
      setCohortNotice(
        `SQLite WAL synced (${data.ingested_count} new, ${data.updated_count} updated, ${data.alerts_generated} alerts, CMI ${data.cmi.toFixed(4)}).`,
      );
      await loadCohortAnalytics();
    } catch {
      setCohortError("Sample cohort ingestion failed.");
    } finally {
      setCohortLoading(false);
    }
  };

  // Benchmarks Loader
  const loadBenchmarks = useCallback(async (q: string, geoLvl: string) => {
    setBenchLoading(true);
    setBenchError(null);
    try {
      const params = new URLSearchParams({ limit: "30" });
      if (q.trim()) params.set("q", q.trim());
      if (geoLvl) params.set("geo_level", geoLvl);
      const res = await fetch(`/api/v1/benchmarks?${params.toString()}`);
      if (!res.ok) {
        setBenchError(await parseErrorMessage(res));
        return;
      }
      setBenchmarks((await res.json()) as BenchmarksListResponse);
    } catch {
      setBenchError("Failed to load CMS benchmarks.");
    } finally {
      setBenchLoading(false);
    }
  }, []);

  useEffect(() => {
    if (activeTab === "audit") void runCounterfactualAudit();
    if (activeTab === "cohort") void loadCohortAnalytics();
    if (activeTab === "benchmarks") void loadBenchmarks(benchQuery, benchGeoLevel);
  }, [
    activeTab,
    benchGeoLevel,
    benchQuery,
    loadBenchmarks,
    loadCohortAnalytics,
    runCounterfactualAudit,
  ]);

  // Animated numeric KPIs
  const animWeight = useAnimatedNumber(groupResult?.cms_benchmark.weight ?? 0);
  const animExpectedUsd = useAnimatedNumber(
    groupResult?.cms_benchmark.expected_payment_usd ?? 0,
  );
  const animFastMs = useAnimatedNumber(
    groupResult?.upstream_parity.fast_latency_ms ?? 0,
    300,
  );
  const animCmi = useAnimatedNumber(analytics?.cmi ?? 0);

  const parityBadge = (() => {
    if (!groupResult) return { cls: "is-neutral", text: "Waiting" };
    if (groupResult.drg_code === "000") {
      return { cls: "is-danger", text: "UNGROUPABLE (000)" };
    }
    if (groupResult.upstream_parity.exact_match === false) {
      return {
        cls: "is-danger",
        text: `PARITY MISMATCH (Upstream ${groupResult.upstream_parity.upstream_drg})`,
      };
    }
    return {
      cls: "is-good",
      text: `Upstream match (${groupResult.upstream_parity.upstream_drg})`,
    };
  })();

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="brand-group">
          <div className="brand-badge" aria-hidden="true">
            <Activity size={20} />
          </div>
          <div>
            <h1 className="brand-title">DRG Reimbursement Studio</h1>
            <p className="brand-subtitle">
              Bit-Exact MS-DRG Engine · SQLite WAL CMI · CC/MCC Compliance Auditor
            </p>
          </div>
        </div>
        <div className="header-actions">
          <div
            className={`status-pill ${groupLoading || auditLoading || cohortLoading ? "is-pending" : ""} ${groupError ? "is-error" : ""}`}
          >
            <span className="status-dot" aria-hidden="true" />
            <span>
              {groupLoading
                ? "Grouping..."
                : meta
                  ? `${meta.default_version} · ${meta.database.benchmark_count} DRG Rates`
                  : "Engine Ready"}
            </span>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={toggleTheme}
            aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}
          >
            <span className="icon-slot" aria-hidden="true">
              <span className={`icon-layer ${theme === "dark" ? "is-visible" : "is-hidden"}`}>
                <Sun size={15} />
              </span>
              <span className={`icon-layer ${theme === "light" ? "is-visible" : "is-hidden"}`}>
                <Moon size={15} />
              </span>
            </span>
            <span>{theme === "dark" ? "Light" : "Dark"}</span>
          </button>
        </div>
      </header>

      <TabNavigation tabs={TABS} activeTab={activeTab} onSelect={setActiveTab} />

      {/* TAB 1: MS-DRG GROUPER & PARITY */}
      {activeTab === "grouper" ? (
        <div
          id="panel-grouper"
          role="tabpanel"
          aria-labelledby="tab-grouper"
          className="tab-panel"
        >
          {groupError ? (
            <div className="inline-alert" role="alert">
              <span>{groupError}</span>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setGroupError(null)}
              >
                Dismiss
              </button>
            </div>
          ) : null}

          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">Assigned MS-DRG</div>
              <div className="kpi-value tabular mono">
                {groupResult ? groupResult.drg_code : "—"}
              </div>
              <div className="kpi-sub">
                {groupResult
                  ? `${groupResult.is_surgical ? "Surgical" : "Medical"} · ${groupResult.severity_tier}`
                  : "Auto-grouping..."}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">Reference Weight</div>
              <div className="kpi-value tabular">{animWeight.toFixed(4)}</div>
              <div className="kpi-sub">
                {groupResult
                  ? `MDC ${groupResult.mdc_code || "Pre-MDC"} · ${groupResult.cms_benchmark.benchmark_source}`
                  : "—"}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">CMS Expected Payment</div>
              <div className="kpi-value tabular">{formatUsd(animExpectedUsd)}</div>
              <div className="kpi-sub">
                {groupResult?.cms_benchmark.payment_variance_usd !== null &&
                groupResult?.cms_benchmark.payment_variance_usd !== undefined
                  ? `Hospital Variance: ${groupResult.cms_benchmark.payment_variance_usd >= 0 ? "+" : ""}${formatUsd(groupResult.cms_benchmark.payment_variance_usd)}`
                  : "National IPPS Reference"}
              </div>
            </div>

            <div className="kpi-card">
              <div className="kpi-label">Engine Parity &amp; Latency</div>
              <div className="kpi-value tabular">{animFastMs.toFixed(3)} ms</div>
              <div className="kpi-sub">
                <span className={`badge ${parityBadge.cls}`}>{parityBadge.text}</span>
              </div>
            </div>
          </div>

          <div className="workbench-grid">
            <section className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">Encounter Clinical Codes</h2>
                  <p className="card-subtitle">
                    Click a preset or edit codes directly — grouping updates automatically.
                  </p>
                </div>
                <button
                  type="button"
                  className={`btn-ghost ${confirmReset ? "is-danger" : ""}`}
                  onClick={handleResetConfirm}
                >
                  <RefreshCw size={14} />
                  <span>{confirmReset ? "Confirm Reset" : "Reset"}</span>
                </button>
              </div>

              <div className="preset-strip" role="group" aria-label="Curated clinical presets">
                {presets.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    className={`preset-pill ${selectedPresetId === p.id ? "is-selected" : ""}`}
                    onClick={() => applyPreset(p)}
                  >
                    {p.label}
                  </button>
                ))}
              </div>

              <div className="field-stack">
                <div>
                  <label htmlFor="dx-input" className="field-label">
                    ICD-10-CM Diagnoses (Principal First, Comma/Space Separated)
                  </label>
                  <textarea
                    id="dx-input"
                    className="textarea-input mono"
                    value={dxInput}
                    onChange={(e) => {
                      setDxInput(e.target.value);
                      scheduleGroup(e.target.value, prInput);
                    }}
                    placeholder="e.g. M17.11, A41.9, I10"
                  />
                </div>

                {dxCodes.length > 0 ? (
                  <div>
                    <div className="field-label">
                      Present-On-Admission (Click Flag to Toggle Y / N / U)
                    </div>
                    <div className="dx-chip-list">
                      {dxCodes.map((code, idx) => {
                        const flag = alignedPoa[idx] ?? "Y";
                        return (
                          <span key={`poa-${idx}-${code}`} className="dx-chip mono">
                            <span>
                              {idx === 0 ? "PDX" : `SDX${idx}`}: {code}
                            </span>
                            <button
                              type="button"
                              className={`poa-btn ${flag === "N" || flag === "U" ? "is-n" : ""}`}
                              onClick={() => cyclePoa(idx)}
                              title="Toggle Present on Admission flag"
                            >
                              POA={flag}
                            </button>
                          </span>
                        );
                      })}
                    </div>
                  </div>
                ) : null}

                <div>
                  <label htmlFor="pr-input" className="field-label">
                    ICD-10-PCS Procedures (7-Char Codes)
                  </label>
                  <input
                    id="pr-input"
                    className="text-input mono"
                    value={prInput}
                    onChange={(e) => {
                      setPrInput(e.target.value);
                      scheduleGroup(dxInput, e.target.value);
                    }}
                    placeholder="e.g. 0SRC0J9"
                  />
                </div>

                <div className="field-row-2">
                  <div>
                    <label htmlFor="ver-select" className="field-label">
                      MS-DRG Version
                    </label>
                    <select
                      id="ver-select"
                      className="select-input"
                      value={version}
                      onChange={(e) => {
                        const next = e.target.value;
                        setVersion(next);
                        void runGroup({ ver: next });
                      }}
                    >
                      {(meta?.supported_versions ?? [{ version: "v43.1" }]).map((v) => (
                        <option key={v.version} value={v.version}>
                          {v.version}
                        </option>
                      ))}
                    </select>
                  </div>
                  <div>
                    <label htmlFor="gender-select" className="field-label">
                      Patient Sex
                    </label>
                    <select
                      id="gender-select"
                      className="select-input"
                      value={gender}
                      onChange={(e) => {
                        const next = e.target.value as "F" | "M";
                        setGender(next);
                        void runGroup({ g: next });
                      }}
                    >
                      <option value="F">Female (F)</option>
                      <option value="M">Male (M)</option>
                    </select>
                  </div>
                </div>
              </div>

              <DisclosurePanel
                title="Billing & Discharge Overrides"
                subtitle="Discharge status, survival flag, submitted charges, and CMS geo"
                isOpen={advancedOpen}
                onToggle={() => setAdvancedOpen((o) => !o)}
              >
                <div className="field-stack">
                  <div className="field-row-2">
                    <div>
                      <label htmlFor="charge-input" className="field-label">
                        Submitted Charge (USD)
                      </label>
                      <input
                        id="charge-input"
                        type="number"
                        className="text-input tabular"
                        value={submittedCharge}
                        onChange={(e) => {
                          setSubmittedCharge(e.target.value);
                          void runGroup({ charge: e.target.value });
                        }}
                      />
                    </div>
                    <div>
                      <label htmlFor="pay-input" className="field-label">
                        Hospital Payment (USD)
                      </label>
                      <input
                        id="pay-input"
                        type="number"
                        className="text-input tabular"
                        value={hospitalPayment}
                        onChange={(e) => {
                          setHospitalPayment(e.target.value);
                          void runGroup({ pay: e.target.value });
                        }}
                      />
                    </div>
                  </div>
                  <div className="field-row-2">
                    <div>
                      <label htmlFor="status-input" className="field-label">
                        Discharge Status
                      </label>
                      <input
                        id="status-input"
                        className="text-input mono"
                        maxLength={2}
                        value={dischargeStatus}
                        onChange={(e) => {
                          setDischargeStatus(e.target.value);
                          if (e.target.value.trim().length === 2) {
                            void runGroup({ ds: e.target.value.trim() });
                          }
                        }}
                      />
                    </div>
                    <div>
                      <label htmlFor="alive-select" className="field-label">
                        Alive at Discharge
                      </label>
                      <select
                        id="alive-select"
                        className="select-input"
                        value={isAlive ? "true" : "false"}
                        onChange={(e) => {
                          const next = e.target.value === "true";
                          setIsAlive(next);
                          void runGroup({ alive: next });
                        }}
                      >
                        <option value="true">Alive (True)</option>
                        <option value="false">Expired (False)</option>
                      </select>
                    </div>
                  </div>
                </div>
              </DisclosurePanel>
            </section>

            <section className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">
                    {groupResult ? groupResult.drg_title : "Grouping Result"}
                  </h2>
                  <p className="card-subtitle">
                    {groupResult
                      ? `${groupResult.mdc_title} · Upstream Latency ${groupResult.upstream_parity.upstream_latency_ms ?? "—"} ms`
                      : "Waiting for API response..."}
                  </p>
                </div>
                <button
                  type="button"
                  className="icon-btn"
                  onClick={() => void handleCopySummary()}
                  disabled={!groupResult}
                >
                  <span className="icon-slot" aria-hidden="true">
                    <span className={`icon-layer ${copiedSummary ? "is-hidden" : "is-visible"}`}>
                      <Copy size={14} />
                    </span>
                    <span className={`icon-layer ${copiedSummary ? "is-visible" : "is-hidden"}`}>
                      <Check size={14} />
                    </span>
                  </span>
                  <span>{copiedSummary ? "Copied" : "Copy"}</span>
                </button>
              </div>

              {groupResult?.sensitivity ? (
                <div className="field-stack">
                  <div className="btn-row">
                    <span
                      className={`badge ${
                        groupResult.sensitivity.upcoding_risk_level === "HIGH"
                          ? "is-danger"
                          : groupResult.sensitivity.upcoding_risk_level === "MEDIUM"
                            ? "is-warn"
                            : "is-good"
                      }`}
                    >
                      Severity Risk: {groupResult.sensitivity.upcoding_risk_level}
                    </span>
                    <span className="badge is-neutral tabular">
                      Max Counterfactual Delta:{" "}
                      {formatUsd(groupResult.sensitivity.max_delta_payment_usd)}
                    </span>
                  </div>

                  {groupResult.sensitivity.poa_exclusions.length > 0 ? (
                    <div className="inline-alert" style={{ background: "var(--warn-soft)", color: "var(--warn)", borderColor: "color-mix(in srgb, var(--warn) 35%, transparent)" }}>
                      <div>
                        <strong>HAC POA Exclusion Active:</strong>{" "}
                        {groupResult.sensitivity.poa_exclusions
                          .map((p) => p.reason)
                          .join(" ")}
                      </div>
                    </div>
                  ) : null}

                  <div className="table-scroll">
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Secondary Dx</th>
                          <th>Tier</th>
                          <th>POA</th>
                          <th>If Dropped</th>
                          <th>Delta Weight</th>
                          <th>Delta USD</th>
                        </tr>
                      </thead>
                      <tbody>
                        {groupResult.sensitivity.drivers.length === 0 ? (
                          <tr>
                            <td colSpan={6} style={{ color: "var(--text-secondary)" }}>
                              No isolated secondary diagnosis elevates the MS-DRG tier.
                            </td>
                          </tr>
                        ) : (
                          groupResult.sensitivity.drivers.map((drv, idx) => (
                            <tr key={`drv-${idx}-${drv.icd_code}`}>
                              <td className="mono">{drv.icd_code}</td>
                              <td>
                                <span className="badge is-warn">{drv.cc_level}</span>
                              </td>
                              <td className="mono">{drv.poa_flag}</td>
                              <td className="mono tabular">
                                {drv.counterfactual_drg} → {drv.baseline_drg}
                              </td>
                              <td className="tabular">+{drv.delta_weight.toFixed(4)}</td>
                              <td className="tabular">+{formatUsd(drv.delta_payment_usd)}</td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>
                </div>
              ) : null}

              <DisclosurePanel
                title="Principal-Diagnosis Swap Permutations & Candidate Hierarchy"
                subtitle={
                  groupResult
                    ? `${groupResult.principal_permutations?.length ?? 0} principal-dx scenarios · ${groupResult.matching_drgs.length} matching DRGs`
                    : "Inspect alternative sequencing"
                }
                isOpen={permutationsOpen}
                onToggle={() => setPermutationsOpen((o) => !o)}
              >
                <div className="table-scroll">
                  <table className="data-table">
                    <thead>
                      <tr>
                        <th>Principal Dx</th>
                        <th>Selected DRG</th>
                        <th>MDC</th>
                        <th>Candidates</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(groupResult?.principal_permutations ?? []).map((perm, idx) => (
                        <tr key={`perm-${idx}-${perm.principal_diagnosis ?? "none"}`}>
                          <td className="mono">{perm.principal_diagnosis ?? "None"}</td>
                          <td className="mono tabular">{perm.drg}</td>
                          <td className="mono">{perm.mdc || "Pre"}</td>
                          <td className="mono">{perm.matching_drgs.join(", ")}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </DisclosurePanel>
            </section>
          </div>
        </div>
      ) : null}

      {/* TAB 2: UPCODING AUDIT & PHI REDACTION */}
      {activeTab === "audit" ? (
        <div
          id="panel-audit"
          role="tabpanel"
          aria-labelledby="tab-audit"
          className="tab-panel"
        >
          {auditError ? (
            <div className="inline-alert" role="alert">
              <span>{auditError}</span>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setAuditError(null)}
              >
                Dismiss
              </button>
            </div>
          ) : null}

          <div className="workbench-grid">
            <section className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">Counterfactual Audit</h2>
                  <p className="card-subtitle">
                    Compare the recorded MS-DRG and preview identifier filtering on synthetic notes.
                  </p>
                </div>
              </div>

              <div className="field-stack">
                <div className="field-row-2">
                  <div>
                    <label htmlFor="rec-drg-input" className="field-label">
                      Hospital Recorded MS-DRG
                    </label>
                    <input
                      id="rec-drg-input"
                      className="text-input mono"
                      value={recordedDrgInput}
                      onChange={(e) => setRecordedDrgInput(e.target.value)}
                    />
                  </div>
                  <div>
                    <label htmlFor="audit-geo" className="field-label">
                      CMS Geo Reference
                    </label>
                    <input
                      id="audit-geo"
                      className="text-input"
                      value={geoCode}
                      onChange={(e) => setGeoCode(e.target.value)}
                    />
                  </div>
                </div>

                <div>
                  <label htmlFor="phi-notes" className="field-label">
                    Synthetic Clinical or Billing Notes
                  </label>
                  <textarea
                    id="phi-notes"
                    className="textarea-input"
                    value={phiNotesInput}
                    onChange={(e) => setPhiNotesInput(e.target.value)}
                  />
                </div>

                <div className="btn-row">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={auditLoading}
                    onClick={() => void runCounterfactualAudit()}
                  >
                    <ShieldAlert size={15} />
                    <span>{auditLoading ? "Auditing..." : "Run Counterfactual Audit"}</span>
                  </button>
                </div>

                {auditResult ? (
                  <div>
                    <div className="field-label">Redacted Export Preview</div>
                    <pre className="pre-box mono">
                      {JSON.stringify(auditResult.redacted_preview, null, 2)}
                    </pre>
                  </div>
                ) : null}
              </div>
            </section>

            <section className="card">
              <div className="card-header">
                <div>
                  <h2 className="card-title">Compliance Findings &amp; Stored Alerts</h2>
                  <p className="card-subtitle">
                    {storedAlerts
                      ? `${storedAlerts.total_alerts} persisted alerts · ${formatUsd(storedAlerts.total_at_risk_usd)} total delta exposure`
                      : "Counterfactual and persisted SQLite WAL alerts"}
                  </p>
                </div>
                {auditResult ? (
                  <span
                    className={`badge ${
                      auditResult.upcoding_risk_level === "HIGH"
                        ? "is-danger"
                        : auditResult.upcoding_risk_level === "MEDIUM"
                          ? "is-warn"
                          : "is-good"
                    }`}
                  >
                    Risk: {auditResult.upcoding_risk_level}
                  </span>
                ) : null}
              </div>

              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Alert Type</th>
                      <th>Severity</th>
                      <th>Driver Dx</th>
                      <th>DRG Shift</th>
                      <th>Delta USD</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(auditResult?.alerts ?? []).concat(storedAlerts?.alerts ?? []).length === 0 ? (
                      <tr>
                        <td colSpan={5} style={{ color: "var(--text-secondary)" }}>
                          No active compliance alerts. Test a POA=N mismatch or ingest sample cohort.
                        </td>
                      </tr>
                    ) : (
                      (auditResult?.alerts ?? [])
                        .concat(storedAlerts?.alerts ?? [])
                        .slice(0, 15)
                        .map((al, idx) => (
                          <tr key={`al-${idx}-${al.alert_type}-${al.baseline_drg}`}>
                            <td className="mono">{al.alert_type}</td>
                            <td>
                              <span
                                className={`badge ${
                                  al.severity === "HIGH" ? "is-danger" : "is-warn"
                                }`}
                              >
                                {al.severity}
                              </span>
                            </td>
                            <td className="mono">{al.driver_dx ?? "—"}</td>
                            <td className="mono tabular">
                              {al.baseline_drg}
                              {al.counterfactual_drg ? ` vs ${al.counterfactual_drg}` : ""}
                            </td>
                            <td className="tabular">{formatUsd(al.delta_payment_usd)}</td>
                          </tr>
                        ))
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </div>
      ) : null}

      {/* TAB 3: COHORT CMI & CMS VARIANCE */}
      {activeTab === "cohort" ? (
        <div
          id="panel-cohort"
          role="tabpanel"
          aria-labelledby="tab-cohort"
          className="tab-panel"
        >
          {cohortError ? (
            <div className="inline-alert" role="alert">
              <span>{cohortError}</span>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setCohortError(null)}
              >
                Dismiss
              </button>
            </div>
          ) : null}

          <div className="card" style={{ marginBottom: 16 }}>
            <div className="card-header" style={{ marginBottom: cohortNotice ? 10 : 0 }}>
              <div>
                <h2 className="card-title">SQLite WAL Inpatient Cohort Analytics</h2>
                <p className="card-subtitle">
                  Idempotent ACID encounter storage, Case Mix Index (CMI), and CMS overrun detection.
                </p>
              </div>
              <div className="btn-row">
                <button
                  type="button"
                  className="btn-primary"
                  disabled={cohortLoading}
                  onClick={() => void ingestSampleCohort()}
                >
                  <Database size={15} />
                  <span>
                    {cohortLoading ? "Syncing..." : "Ingest Sample Cohort (6 Cases)"}
                  </span>
                </button>
              </div>
            </div>
            {cohortNotice ? (
              <div className="badge is-good cohort-notice" role="status">{cohortNotice}</div>
            ) : null}
          </div>

          <div className="kpi-grid">
            <div className="kpi-card">
              <div className="kpi-label">Case Mix Index (CMI)</div>
              <div className="kpi-value tabular">{animCmi.toFixed(4)}</div>
              <div className="kpi-sub">
                Across {analytics?.total_cases ?? 0} inpatient admissions
              </div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Surgical Share</div>
              <div className="kpi-value tabular">
                {analytics ? `${analytics.surgical_share_pct.toFixed(1)}%` : "0.0%"}
              </div>
              <div className="kpi-sub">
                {analytics?.surgical_cases ?? 0} Surgical · {analytics?.medical_cases ?? 0} Medical
              </div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">CMS Overrun Cases</div>
              <div className="kpi-value tabular">{analytics?.overrun_case_count ?? 0}</div>
              <div className="kpi-sub">
                {analytics ? `${analytics.overrun_rate_pct.toFixed(1)}% above CMS reference` : "—"}
              </div>
            </div>
            <div className="kpi-card">
              <div className="kpi-label">Net Payment Variance</div>
              <div className="kpi-value tabular">
                {formatUsd(analytics?.total_payment_variance_usd)}
              </div>
              <div className="kpi-sub">
                Avg CMS Expected {formatUsd(analytics?.avg_cms_expected_payment_usd)}
              </div>
            </div>
          </div>

          <div className="workbench-grid">
            <section className="card">
              <div className="card-header">
                <h2 className="card-title">MDC Distribution</h2>
              </div>
              {(analytics?.mdc_distribution ?? []).length === 0 ? (
                <p className="card-subtitle">
                  No encounters ingested yet. Click &ldquo;Ingest Sample Cohort&rdquo; above.
                </p>
              ) : (
                analytics?.mdc_distribution.map((m, idx) => (
                  <div key={`mdc-${idx}-${m.mdc_code}`} className="bar-row">
                    <div className="bar-meta">
                      <span>
                        <strong className="mono">MDC {m.mdc_code || "Pre"}</strong> · {m.mdc_title}
                      </span>
                      <span className="tabular">
                        {m.case_count} ({m.share_pct}%)
                      </span>
                    </div>
                    <div className="bar-track">
                      <div
                        className="bar-fill"
                        style={{ transform: `scaleX(${m.share_pct / 100})` }}
                      />
                    </div>
                  </div>
                ))
              )}
            </section>

            <section className="card">
              <div className="card-header">
                <h2 className="card-title">Top Payment Overrun Encounters (PHI Redacted)</h2>
              </div>
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Patient Token</th>
                      <th>DRG</th>
                      <th>CMS Expected</th>
                      <th>Hospital Paid</th>
                      <th>Variance</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(analytics?.top_overrun_cases ?? []).length === 0 ? (
                      <tr>
                        <td colSpan={5} style={{ color: "var(--text-secondary)" }}>
                          No overrun rows yet.
                        </td>
                      </tr>
                    ) : (
                      analytics?.top_overrun_cases.map((row, idx) => (
                        <tr key={`ovr-${idx}-${row.case_id}`}>
                          <td className="mono">{row.patient_token}</td>
                          <td className="mono tabular">{row.drg_code}</td>
                          <td className="tabular">{formatUsd(row.cms_expected_payment_usd)}</td>
                          <td className="tabular">{formatUsd(row.hospital_payment_usd)}</td>
                          <td>
                            <span
                              className={`badge ${
                                row.payment_variance_usd > 0 ? "is-danger" : "is-good"
                              } tabular`}
                            >
                              {row.payment_variance_usd >= 0 ? "+" : ""}
                              {formatUsd(row.payment_variance_usd)}
                            </span>
                          </td>
                        </tr>
                      ))
                    )}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        </div>
      ) : null}

      {/* TAB 4: CMS BENCHMARKS EXPLORER */}
      {activeTab === "benchmarks" ? (
        <div
          id="panel-benchmarks"
          role="tabpanel"
          aria-labelledby="tab-benchmarks"
          className="tab-panel"
        >
          {benchError ? (
            <div className="inline-alert" role="alert">
              <span>{benchError}</span>
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setBenchError(null)}
              >
                Dismiss
              </button>
            </div>
          ) : null}

          <section className="card">
            <div className="card-header">
              <div>
                <h2 className="card-title">CMS MS-DRG Reimbursement Benchmarks</h2>
                <p className="card-subtitle">
                  {benchmarks
                    ? `Showing ${benchmarks.items.length} of ${benchmarks.total_rows} rows · ${benchmarks.national_avg_payment_usd > 0 ? `Discharge-weighted national mean ${formatUsd(benchmarks.national_avg_payment_usd)}` : "Demo reference rows"}`
                    : "Loading CMS IPPS reference table..."}
                </p>
              </div>
              <div className="btn-row">
                <input
                  aria-label="Search CMS DRGs"
                  className="text-input"
                  style={{ width: 220 }}
                  placeholder="Search DRG code or title..."
                  value={benchQuery}
                  onChange={(e) => setBenchQuery(e.target.value)}
                />
                <select
                  aria-label="Filter geography level"
                  className="select-input"
                  style={{ width: 150 }}
                  value={benchGeoLevel}
                  onChange={(e) => setBenchGeoLevel(e.target.value)}
                >
                  <option value="">All Geographies</option>
                  {(benchmarks?.geo_levels ?? ["National"]).map((lvl) => (
                    <option key={lvl} value={lvl}>
                      {lvl}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {benchLoading && !benchmarks ? (
              <p className="card-subtitle">Loading benchmarks...</p>
            ) : (
              <div className="table-scroll">
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>DRG</th>
                      <th>Geo</th>
                      <th>Description</th>
                      <th>Reference Weight</th>
                      <th>Avg Covered Charge</th>
                      <th>Avg Total Payment</th>
                      <th>Avg Medicare Pay</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(benchmarks?.items ?? []).map((item, idx) => (
                      <tr key={`bm-${idx}-${item.geo_code}-${item.drg_code}`}>
                        <td className="mono tabular">{item.drg_code}</td>
                        <td className="mono">{item.geo_code}</td>
                        <td>{item.drg_desc}</td>
                        <td className="tabular">{item.relative_weight.toFixed(4)}</td>
                        <td className="tabular">{formatUsd(item.avg_covered_charges)}</td>
                        <td className="tabular">{formatUsd(item.avg_total_payments)}</td>
                        <td className="tabular">{formatUsd(item.avg_medicare_payments)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      ) : null}

      <footer
        style={{
          marginTop: 22,
          fontSize: "0.75rem",
          color: "var(--text-muted)",
          display: "flex",
          justifyContent: "space-between",
          gap: 12,
          flexWrap: "wrap",
        }}
      >
        <span>
          <AlertTriangle size={12} style={{ verticalAlign: "-2px", marginRight: 4 }} />
          MS-DRG grouping verified bit-exact against upstream yubin-park/drgpy (Apache-2.0)
        </span>
        <span className="mono">
          {meta ? `Baseline SHA ${meta.upstream_baseline_sha.slice(0, 12)}` : "drg-reimbursement-db"}
        </span>
      </footer>
    </div>
  );
}

export default App;
