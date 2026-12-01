export interface Unit {
  id: number;
  code: string;
  name: string;
  capacity_mw: number;
  boiler_model: string;
  turbine_model: string;
  design_net_coal_rate: number;
  design_boiler_eff: number;
  design_pipe_eff: number;
  design_turbine_eff: number;
  design_heat_rate: number;
  design_aux_ratio: number;
  design_ash_ar: number;
  design_coal_lhv: number;
  commission_date: string | null;
  is_active: boolean;
}

export interface EfficiencyRecord {
  id: number;
  unit_id: number;
  ts: string;
  load_mw: number;
  gross_coal_rate: number;
  net_coal_rate: number;
  boiler_eff: number;
  pipe_eff: number;
  turbine_eff: number;
  gross_eff: number;
  net_eff: number;
  heat_rate: number;
  aux_ratio: number;
  excess_air: number;
  q2: number;
  q3: number;
  q4: number;
  q5: number;
  q6: number;
}

export interface Deviation {
  id: number;
  unit_id: number;
  ts: string;
  indicator: string;
  label: string;
  actual_value: number;
  target_value: number;
  deviation: number;
  coal_rate_impact: number;
  severity: string;
}

export interface ModelEvaluation {
  input_snapshot?: Record<string, number>;
  input_sha256?: string;
  mode: "PRIOR" | "REGRESSION";
  reason: string;
  valid_samples: number;
  rejected_samples: number;
  train_samples: number;
  validation_samples: number;
  validation_mae: number | null;
  baseline_mae: number | null;
  dataset_sha256: string | null;
  feature_ranges?: Record<string, number[]>;
  snapshot_id?: number;
  history_start?: string | null;
  history_end?: string | null;
}

export interface Optimization {
  id: number;
  unit_id: number;
  code: string;
  ts: string;
  load_mw: number;
  current_o2: number;
  recommended_o2: number;
  current_flue_temp: number;
  current_fly_ash_carbon: number;
  recommended_secondary_air: string;
  recommended_mill_combo: string;
  predicted_coal_rate_drop: number;
  predicted_saving_yuan_day: number;
  confidence: number;
  model_version: string;
  rationale: string;
  evaluation: ModelEvaluation | null;
  status: string;
}

export interface EnergyReport {
  id: number;
  unit_id: number;
  code: string;
  period_type: string;
  period_start: string;
  period_end: string;
  avg_net_coal_rate: number;
  target_net_coal_rate: number;
  coal_rate_deviation: number;
  avg_boiler_eff: number;
  avg_heat_rate: number;
  avg_aux_ratio: number;
  total_gen_mwh: number;
  coal_saving_t: number;
  cost_saving_yuan: number;
  co2_reduction_t: number;
  top_deviations: string;
  summary: string;
  status: string;
  created_at: string;
}

export interface Alert {
  id: number;
  unit_id: number;
  code: string;
  category: string;
  level: string;
  title: string;
  measured_value: number;
  threshold_value: number;
  message: string;
  status: string;
  triggered_at: string;
  closed_at: string | null;
}

export interface DashboardUnitCard {
  unit_id: number;
  code: string;
  name: string;
  capacity_mw: number;
  load_mw?: number;
  net_coal_rate?: number;
  design_net_coal_rate?: number;
  deviation?: number;
  boiler_eff?: number;
  heat_rate?: number;
  aux_ratio?: number;
  ts?: string;
  status: string;
}

export interface DashboardOverview {
  fleet: {
    unit_count: number;
    total_load_mw: number;
    avg_net_coal_rate: number;
    open_alerts: number;
    critical_alerts: number;
    pending_optimizations: number;
    adopted_saving_yuan_day: number;
  };
  units: DashboardUnitCard[];
}

export interface OperatingSnapshotSummary {
  id: number;
  ts: string;
  load_mw: number;
  flue_gas_temp: number;
  flue_o2: number;
  fly_ash_carbon: number;
  coal_flow_tph: number;
  coal_lhv: number;
}

// ---- PP-080 / PP-139 电价、负荷、检修与燃料协同情景比选 ----
export interface MarketSlotInput {
  slot_id: string;
  duration_hours: number;
  electricity_price_cny_mwh: number;
  dispatch_min_mw: number;
  dispatch_max_mw: number;
  maintenance_outage: boolean;
}

export interface UnitDispatchConstraintsInput {
  min_stable_load_mw: number;
  max_ramp_mw_per_hour: number;
  standard_coal_price_cny_per_tonne: number;
  startup_cost_cny: number;
  part_load_heat_rate_penalty: number;
  initial_online: boolean;
  initial_load_mw: number;
}

export interface PlanSlotEntryInput {
  slot_id: string;
  target_load_mw: number;
}

export interface EconomicScenarioCompareRequest {
  unit_code: string;
  slots: MarketSlotInput[];
  constraints: UnitDispatchConstraintsInput;
  plan_a: PlanSlotEntryInput[];
  plan_b: PlanSlotEntryInput[];
  assumption_evidence: string;
}

export interface DispatchSlotDetail {
  slot_id: string;
  maintenance_outage: boolean;
  target_load_mw: number;
  online: boolean;
  startup_triggered: boolean;
  effective_net_coal_rate_g_kwh: number;
  net_energy_mwh: number;
  standard_coal_tonnes: number;
  revenue_cny: number;
  fuel_cost_cny: number;
  startup_cost_cny: number;
  gross_margin_cny: number;
  violations: string[];
}

export interface DispatchPlanResult {
  feasible: boolean;
  violations: string[];
  startup_count: number;
  total_net_energy_mwh: number;
  weighted_net_coal_rate_g_kwh: number;
  total_standard_coal_tonnes: number;
  total_revenue_cny: number;
  total_fuel_cost_cny: number;
  total_startup_cost_cny: number;
  total_gross_margin_cny: number;
  slot_details: DispatchSlotDetail[];
}

export interface EconomicScenarioCompareResponse {
  scope: string;
  unit_code: string;
  unit_design_basis: {
    capacity_mw: number;
    design_net_coal_rate_g_kwh: number;
    design_aux_ratio_pct: number;
  };
  recommended_plan: "plan_a" | "plan_b" | "none_feasible" | "equal";
  margin_diff_cny: number;
  assumptions: string[];
  plan_a: DispatchPlanResult;
  plan_b: DispatchPlanResult;
}

// ---- PP-090 / PP-139 燃烧优化执行效果归因与策略反馈 ----
export interface OutcomeVerifyPayload {
  request_id: string;
  baseline_snapshot_id: number;
  post_snapshot_id: number;
  executed_action: string;
  executed_at: string;
  max_load_drift_pct: number;
  max_coal_lhv_drift_pct: number;
  review_notes: string;
}

export interface OptimizationOutcomeRecord {
  id: number;
  request_id: string;
  suggestion_id: number;
  suggestion_code: string | null;
  unit_id: number;
  baseline_snapshot_id: number;
  post_snapshot_id: number;
  executed_action: string;
  executed_at: string;
  predicted: {
    coal_rate_drop_g_kwh: number;
    saving_yuan_day: number;
  };
  measured: {
    coal_rate_drop_g_kwh: number;
    attributed_saving_yuan_day: number;
    prediction_error_g_kwh: number;
  };
  confounding_control: {
    load_drift_pct: number;
    coal_lhv_drift_pct: number;
    o2_actual_delta: number;
    status: string;
  };
  verdict:
    | "EFFECTIVE_CONFIRMED"
    | "UNDERPERFORMED"
    | "DEGRADED_REVIEW_REQUIRED"
    | "CONFOUNDED_INCONCLUSIVE";
  review_notes: string;
  evidence: {
    unadjusted_raw_saving_yuan_day: number;
    attributed_measured_saving_yuan_day: number;
    baseline?: Record<string, number | string>;
    post_execution?: Record<string, number | string>;
  };
  created_by: string;
  created_at: string;
}

export interface RetrospectiveFailureItem {
  suggestion_id: number;
  suggestion_code: string | null;
  verdict: string;
  predicted_drop_g_kwh: number;
  measured_drop_g_kwh: number;
  prediction_error_g_kwh: number;
  review_notes: string;
}

export interface PolicyFeedbackSummary {
  total_verified_outcomes: number;
  comparable_count: number;
  confounded_excluded_count: number;
  effective_count: number;
  underperformed_count: number;
  degraded_count: number;
  predicted_vs_measured_comparable: {
    predicted_mean_drop_g_kwh: number | null;
    measured_mean_drop_g_kwh: number | null;
    mean_prediction_error_g_kwh: number | null;
    overestimation_rate: number | null;
    total_predicted_saving_yuan_day: number;
    total_attributed_measured_saving_yuan_day: number;
  };
  policy_feedback_action:
    | "INSUFFICIENT_COMPARABLE_OUTCOMES"
    | "RECALIBRATE_SENSITIVITY_OVERESTIMATING"
    | "POLICY_TRACKING_ACCEPTABLE";
  retrospective_failures: RetrospectiveFailureItem[];
}
