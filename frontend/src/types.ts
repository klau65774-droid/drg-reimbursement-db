export interface SupportedVersion {
  version: string;
  effective_date: string;
  is_default: string;
}

export interface MetaResponse {
  service: string;
  default_version: string;
  upstream_baseline_sha: string;
  base_rate_usd: number;
  max_body_bytes: number;
  supported_versions: SupportedVersion[];
  cache: {
    hits: number;
    misses: number;
    size: number;
    maxsize: number;
  };
  database: {
    case_count: number;
    benchmark_count: number;
    alert_count: number;
  };
}

export interface GroupRequestPayload {
  diagnoses: string[];
  procedures: string[];
  poa?: string[] | Record<string, string> | null;
  gender: "F" | "M";
  is_alive: boolean;
  discharge_status: string;
  version?: string | null;
  service_date?: string | null;
  submitted_charge_usd?: number | null;
  hospital_payment_usd?: number | null;
  geo_code: string;
  include_sensitivity: boolean;
  include_upstream_parity: boolean;
  include_permutations: boolean;
}

export interface PresetItem {
  id: string;
  label: string;
  summary: string;
  payload: Partial<GroupRequestPayload> & {
    diagnoses: string[];
    procedures: string[];
  };
}

export interface SeverityDriverItem {
  icd_code: string;
  cc_level: string;
  poa_flag: string;
  counterfactual_drg: string;
  baseline_drg: string;
  delta_weight: number;
  delta_payment_usd: number;
  poa_flip_drg: string | null;
}

export interface PoaExclusionItem {
  icd_code: string;
  cc_level: string;
  poa_flag: string;
  excluded_from_drg_elevation: boolean;
  would_elevate_if_poa_y: boolean;
  hypothetical_poa_y_drg: string | null;
  reason: string;
}

export interface PermutationItem {
  principal_diagnosis: string | null;
  secondary_diagnoses: string[];
  procedures: string[];
  drg: string;
  drg_title: string;
  mdc: string;
  matching_drgs: string[];
}

export interface GroupResponse {
  drg_code: string;
  drg_title: string;
  mdc_code: string;
  mdc_title: string;
  version: string;
  is_surgical: boolean;
  is_medical: boolean;
  severity_tier: string;
  normalized_diagnoses: string[];
  normalized_procedures: string[];
  normalized_poa: string[];
  pdx_truncated_from: string | null;
  unmapped_diagnoses: string[];
  unmapped_procedures: string[];
  matching_drgs: string[];
  cms_benchmark: {
    weight: number;
    expected_payment_usd: number;
    avg_covered_charge_usd: number;
    avg_total_payment_usd: number;
    avg_medicare_payment_usd: number;
    geo_code: string;
    benchmark_source: string;
    charge_variance_usd: number | null;
    payment_variance_usd: number | null;
  };
  upstream_parity: {
    checked: boolean;
    upstream_drg: string | null;
    exact_match: boolean | null;
    fast_latency_ms: number;
    upstream_latency_ms: number | null;
    speedup_ratio: number | null;
  };
  sensitivity: {
    has_severity_elevation: boolean;
    baseline_tier: string;
    drivers: SeverityDriverItem[];
    poa_exclusions: PoaExclusionItem[];
    upcoding_risk_level: string;
    max_delta_payment_usd: number;
  } | null;
  principal_permutations: PermutationItem[] | null;
}

export interface AuditAlertItem {
  alert_id?: string;
  case_id?: string;
  patient_token?: string;
  drg_version?: string;
  alert_type: string;
  severity: string;
  driver_dx: string | null;
  baseline_drg: string;
  counterfactual_drg: string | null;
  delta_payment_usd: number;
  detail: string;
  created_at?: string;
}

export interface AuditEncounterResponse {
  drg_code: string;
  drg_title: string;
  mdc_code: string;
  version: string;
  severity_tier: string;
  baseline_weight: number;
  baseline_expected_payment_usd: number;
  has_severity_elevation: boolean;
  upcoding_risk_level: string;
  max_delta_payment_usd: number;
  drivers: SeverityDriverItem[];
  poa_exclusions: PoaExclusionItem[];
  alerts: AuditAlertItem[];
  redacted_preview: Record<string, unknown>;
}

export interface StoredAlertsResponse {
  total_alerts: number;
  high_risk_count: number;
  poa_violation_count: number;
  recorded_mismatch_count: number;
  total_at_risk_usd: number;
  alerts: AuditAlertItem[];
}

export interface CohortAnalyticsResponse {
  total_cases: number;
  cmi: number;
  avg_cms_expected_payment_usd: number;
  avg_hospital_payment_usd: number;
  avg_submitted_charge_usd: number;
  total_payment_variance_usd: number;
  overrun_case_count: number;
  overrun_rate_pct: number;
  surgical_cases: number;
  medical_cases: number;
  surgical_share_pct: number;
  mdc_distribution: {
    mdc_code: string;
    mdc_title: string;
    case_count: number;
    share_pct: number;
    avg_weight: number;
  }[];
  top_drgs: {
    drg_code: string;
    drg_title: string;
    case_count: number;
    avg_weight: number;
    cms_avg_payment_usd: number;
    hospital_avg_payment_usd: number | null;
    variance_usd: number | null;
  }[];
  top_overrun_cases: {
    case_id: string;
    patient_token: string;
    drg_code: string;
    recorded_drg: string | null;
    cms_expected_payment_usd: number;
    hospital_payment_usd: number | null;
    payment_variance_usd: number;
    submitted_charge_usd: number | null;
  }[];
}

export interface BenchmarksListResponse {
  total_rows: number;
  geo_levels: string[];
  national_avg_payment_usd: number;
  items: {
    geo_level: string;
    geo_code: string;
    geo_name: string;
    drg_code: string;
    drg_desc: string;
    mdc_code: string;
    is_surgical: boolean;
    total_discharges: number;
    avg_covered_charges: number;
    avg_total_payments: number;
    avg_medicare_payments: number;
    relative_weight: number;
    source_name: string;
  }[];
}
