// Response shapes of the report endpoints that FastAPI documents as plain objects (no response_model), so they are
// not in the generated schema. They mirror what the Streamlit pages read (dashboard/pages/*.py). Numbers may arrive
// as numbers or exact decimal strings, hence Num.
import type { Num } from "@/lib/utils";

export type Risk = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW" | "UNKNOWN" | string;

export interface Location {
  id: number;
  code: string;
  name: string;
  type: string;
  city: string | null;
  country: string | null;
  is_active: boolean;
  is_default?: boolean;
}

export interface BiLocationRow {
  location_code: string;
  location_name: string;
  type: string;
  city: string | null;
  country: string | null;
  is_default: boolean;
  products: Num;
  on_hand_units: Num;
  stock_value: Num;
  stockout_high: Num;
  coverage_high: Num;
  reorder_now: Num;
}

export interface TopRiskRow {
  product_code: string;
  product_name: string;
  inventory: Num;
  daily_demand: Num;
  coverage_days: Num;
  supplier_name: string | null;
  lead_time: Num;
  overall_risk: Risk;
  stockout_reason: string | null;
}

export interface HighRiskSupplierRow {
  supplier_name: string;
  location: string | null;
  lead_time: Num;
  reliability: Num;
  products_supplied: Num;
  reason: string | null;
}

export interface BusinessIntelligence {
  scope: string;
  overall_risk: Risk;
  summary: string;
  kpis: {
    products: number;
    suppliers: number;
    locations?: number;
    base_currency?: string;
    total_inventory_units: Num;
    total_daily_demand: Num;
    total_inventory_value: Num;
    total_inventory_value_at_price?: Num;
    working_capital?: Num;
    open_order_value?: Num;
    open_purchase_orders: Num;
    reorder_now: Num;
    imbalanced_products?: Num;
    products_valued_at_price?: number;
    open_orders_cost_estimated?: number;
  };
  recommendations: string[];
  distributions: {
    inventory_risk: Record<string, number>;
    stockout_risk: Record<string, number>;
    supplier_risk: Record<string, number>;
  };
  top_risks: TopRiskRow[];
  high_risk_suppliers: HighRiskSupplierRow[];
  by_location?: BiLocationRow[];
}

export interface SnapshotSummaryPoint {
  snapshot_date: string;
  products: number;
  high_risk: number;
  medium_risk: number;
  stockout_high: number;
  reorder_now: number;
  locations_at_risk: number;
  inventory_value: Num;
  open_alerts: number;
  base_currency?: string;
}

export interface InventoryLocationRisk {
  location_code: string;
  available: Num;
  daily_demand: Num;
  coverage_days: Num;
  overall_risk: Risk;
  stockout_risk: Risk;
  demand_estimated: boolean;
  stockout_reason: string | null;
}

export interface InventoryRiskRow {
  product_id: number;
  product_code: string;
  product_name: string;
  on_hand: Num;
  reserved: Num;
  available: Num;
  daily_demand: Num;
  coverage_days: Num;
  supplier_name: string | null;
  lead_time: Num;
  risk: Risk;
  stockout_risk: Risk;
  overall_risk: Risk;
  stockout_reason: string | null;
  demand_estimated?: boolean;
  locations_at_risk?: number;
  locations?: InventoryLocationRisk[];
}

export interface SupplierRiskRow {
  supplier_id?: number;
  supplier_name: string;
  location: string | null;
  lead_time: Num;
  reliability: Num;
  products_supplied: number;
  products_offered?: number;
  risk: Risk;
  risk_score: Num;
  external_risk_score?: Num;
  reason: string | null;
  explanation?: string | null;
}

export interface SupplierConcentration {
  base_currency: string;
  thresholds: { high_share: number; medium_share: number };
  summary: {
    sourced_products: number;
    concentration_risk: Risk;
    top_supplier_name: string | null;
    top_supplier_spend_share: number;
    single_source_skus: number;
    single_source_spend_share: number;
    hhi: number;
    total_estimated_annual_spend: Num;
    products_with_estimated_cost: number;
  };
  suppliers: Array<{ supplier_name: string; spend_share: number; sku_share: number; concentration_risk: Risk }>;
  single_source_products: Array<{
    product_code: string;
    product_name: string;
    supplier_name: string;
    estimated_annual_spend: Num;
    cost_estimated: boolean;
  }>;
}

export interface ForecastPoint {
  day: number;
  predicted_demand: number;
  lower: number;
  upper: number;
}

export interface ProductForecast {
  product_name: string;
  method: string;
  history_points: number;
  mae?: number | null;
  note?: string | null;
  forecast: ForecastPoint[];
  history?: Array<{ date: string; quantity: number }>;
}

export interface AdhocForecast {
  method: string;
  forecast: ForecastPoint[];
}

export interface ReplenishmentPlan {
  location_id?: number;
  location_code?: string;
  supplier_id?: number | null;
  supplier_name?: string | null;
  action: string;
  recommended_order_qty: Num;
  recommended_purchase_qty?: Num;
  purchase_uom?: string | null;
  base_uom?: string | null;
  estimated_order_cost: Num;
  order_cost_basis?: string;
}

export interface ReplenishmentRow extends ReplenishmentPlan {
  product_id: number;
  product_code: string;
  product_name: string;
  selection_reason?: string | null;
  available: Num;
  on_order: Num;
  daily_demand: Num;
  lead_time: Num;
  safety_stock: Num;
  reorder_point: Num;
  unrounded_order_qty?: Num;
  rounding_reason?: string | null;
  base_currency?: string;
  assumptions?: string[];
  locations?: ReplenishmentPlan[];
  locations_to_reorder?: Num;
}

export interface SimulationResult {
  product_name: string;
  supplier_name: string | null;
  lead_time: Num;
  reliability: number;
  demand_source: string;
  reorder_point: Num;
  replenishment_enabled: boolean;
  risk: Risk;
  stockout_day: number | null;
  fill_rate: number;
  stockout_probability: number | null;
  lost_sales: Num;
  impact: { fill_rate_change: number; lost_revenue: Num };
  baseline_comparison: { stockout_day: number | null; fill_rate: number; lost_sales: Num };
  daily: Array<{ day: number; demand: Num; received: Num; ordered: Num; inventory: Num; lost_sales: Num }>;
  bands?: Array<{ day: number; p10: Num; p50?: Num; p90: Num }> | null;
}

export interface SupplierOption {
  supplier_id?: number;
  supplier_name: string;
  supplier_sku?: string | null;
  unit_cost: Num;
  currency: string | null;
  effective_unit_cost: Num;
  unit_cost_vs_current?: Num;
  moq?: Num;
  order_multiple?: Num;
  lead_time: Num;
  lead_time_vs_current?: Num;
  reliability: Num;
  risk: Risk;
  score: Num;
  arrives_before_stockout: boolean;
}

export interface AlternativeSuppliersResult {
  base_currency?: string;
  coverage_days: number | null;
  message?: string | null;
  current_supplier: null | {
    supplier_name: string;
    unit_cost_base?: Num;
    cost_note?: string | null;
    lead_time: Num;
    reliability: Num;
    moq?: Num;
    order_multiple?: Num;
    risk: Risk;
  };
  alternative_suppliers: SupplierOption[];
}

export interface AssistantResult {
  response?: string;
  intent?: string;
  provider?: string | null;
  llm?: { model?: string; tools_used?: string[]; fallback_reason?: string | null } | null;
  results?: Record<string, Record<string, unknown>>;
  error?: string;
}

export interface AssistantEnvelope {
  result: AssistantResult;
}
// ---- Monitor pages: alerts, expiry risk, supply network, external signals ----

export type Severity = "INFO" | "WARNING" | "CRITICAL";

export interface ExpiryLotRow {
  product_id: number;
  product_code: string;
  product_name: string;
  location_id: number;
  location_code: string;
  lot_id: number;
  lot_code: string;
  expiry_date: string;
  days_to_expiry: number;
  status: "EXPIRED" | "AT_RISK";
  on_hand: Num;
  expected_use: Num;
  at_risk_quantity: Num;
  at_risk_value: Num;
  daily_demand: Num;
  demand_estimated?: boolean;
}

export interface ExpiryReport {
  as_of: string;
  days: number;
  location_id: number | null;
  base_currency: string | null;
  summary: {
    lots_at_risk: number;
    quantity_at_risk: Num;
    value_at_risk: Num;
    value_complete: boolean;
    expired_lots: number;
    expired_quantity: Num;
  };
  lots: ExpiryLotRow[];
}

export type NodeType = "supplier" | "location";

export interface NetworkNode {
  id: string;
  type: NodeType;
  ref_id: number;
  name: string;
  code: string | null;
  kind: string;
  latitude: number | null;
  longitude: number | null;
  has_coordinates: boolean;
  city: string | null;
  country: string | null;
  is_active: boolean;
  risk: Risk;
  risk_score: number;
  risk_reason: string;
  external_risk?: { score: number; internal_score: number; external_score: number; weight: number; explanation: string | null } | null;
  metrics: { open_orders?: number; open_order_quantity?: Num; products?: number; [key: string]: Num | undefined };
}

export type NetworkEdgeKind = "lane" | "potential" | "transfer";

export interface NetworkEdge {
  id: string;
  kind: NetworkEdgeKind;
  source: string;
  target: string;
  orders?: number;
  quantity?: Num;
  products?: number;
  lead_time_days?: number;
  on_time_pct?: number | null;
  lead_time_actual_days?: number | null;
  lead_time_promised_days?: number | null;
}

export interface NetworkEvent {
  id: number;
  provider: string;
  type: string;
  severity: Severity;
  title: string;
  latitude: number | null;
  longitude: number | null;
  effective_radius_km: number;
  starts_at: string | null;
  ends_at: string | null;
  source_url: string | null;
  node_ids: string[];
}

export interface NetworkResponse {
  generated_at: string;
  window_days: number;
  base_currency: string;
  nodes: NetworkNode[];
  edges: NetworkEdge[];
  unplaced_node_ids: string[];
  events: NetworkEvent[];
  summary: {
    suppliers: number;
    locations: number;
    lanes: number;
    potential_lanes: number;
    transfer_lanes: number;
    nodes_without_coordinates: number;
    purchase_orders_truncated: boolean;
  };
}

export interface NodeProduct {
  product_id: number;
  product_code: string;
  product_name: string;
  // supplier nodes
  is_preferred?: boolean;
  lead_time_days?: Num;
  unit_cost?: Num;
  currency?: string | null;
  // location nodes
  on_hand?: Num;
  available?: Num;
  daily_demand?: Num;
  coverage_days?: Num;
  risk?: Risk;
}

export interface NodeOpenOrder {
  id: number;
  product_code: string;
  product_name: string;
  location_code: string | null;
  quantity: Num;
  order_date: string;
  expected_date: string;
  overdue: boolean;
}

export interface NodeDetails {
  node_type: NodeType;
  node_id: number;
  name: string;
  products: NodeProduct[];
  products_total: number;
  open_orders: NodeOpenOrder[];
  open_orders_total: number;
}

export interface DisruptionProductRow {
  product_id: number;
  product_code: string;
  product_name: string;
  risk: Risk;
  impacted: boolean;
  stockout_probability: Num;
  stockout_day: number | null;
  additional_lost_units: Num;
  revenue_at_risk: Num;
  has_alternative: boolean;
}

export interface DisruptionResult {
  node: { type: NodeType; id: number; name: string };
  scenario: { name: string; disruption_days: number; assumptions: string };
  summary: {
    affected_products: number;
    simulated_products: number;
    truncated: boolean;
    impacted_products: number;
    lost_units: Num;
    revenue_at_risk: Num;
    revenue_unknown_products: number;
    base_currency: string;
    impacted_locations: number;
    blocked_open_orders: number;
    blocked_open_quantity: Num;
  };
  products: DisruptionProductRow[];
  locations: Array<{ location_id: number; code: string; name: string; impacted_products: number; reason: string }>;
}

export interface GeocodeResult {
  provider: string;
  geocoded: number;
  from_cache: number;
  not_found: number;
  no_address: number;
  remaining: number;
  error: string | null;
}

export interface SignalMatch {
  match_kind: string;
  distance_km: number | null;
  supplier_id: number | null;
  location_id: number | null;
  node_name: string | null;
}

export interface ExternalEvent {
  id: number;
  provider: string;
  scope: "COMPANY" | "GLOBAL";
  type: string;
  severity: Severity;
  severity_label?: string | null;
  category?: string | null;
  title: string;
  starts_at: string | null;
  ends_at: string | null;
  source_url: string | null;
  active: boolean;
  matches: SignalMatch[];
}

export interface SignalSettings {
  enabled: boolean;
  external_risk_weight: number;
  weather_radius_km: number;
  disaster_radius_km: number;
  news_feeds: string[];
  alert_min_severity: Severity;
  server_enabled: boolean;
  server_providers: string[];
  attribution: string[];
  min_name_length: number;
  max_news_feeds: number;
}

export interface SignalRefreshResult {
  status: string;
  alerts?: { created?: number; resolved?: number };
}

// ---- Plan pages: purchasing, bill of materials, forecast accuracy, scenarios ----

export interface AccuracyMetrics {
  n_points: number;
  mape: number | null;
  wmape: number | null;
  bias: number | null;
  coverage: number | null;
}

export interface AccuracyWindow extends AccuracyMetrics {
  window_days: number;
  products: number;
}

export interface AccuracyModelRow extends AccuracyMetrics {
  model: string;
}

export interface AccuracyProductRow extends AccuracyMetrics {
  product_id: number;
  product_code: string;
  product_name: string;
  total_demand: number;
}

export interface AccuracyReport {
  as_of: string | null;
  window_days: number;
  location_id: number | null;
  windows: AccuracyWindow[];
  summary: AccuracyWindow | null;
  by_model: AccuracyModelRow[];
  worst_products: AccuracyProductRow[];
}

export interface AccuracyTrendPoint {
  as_of: string;
  window_days: number;
  products: number;
  n_points: number;
  wmape: number | null;
  mape: number | null;
  bias: number | null;
  coverage: number | null;
}

export interface ForecastModelChoice {
  product_id: number;
  model: string;
  reason: string | null;
  selected_at: string | null;
}

export type ProductType = "RAW" | "COMPONENT" | "FINISHED" | "RESALE" | string;

export interface BomTreeLine {
  level: number;
  path: string[];
  line_id: number;
  parent_id: number;
  parent_code: string;
  product_id: number;
  product_code: string;
  product_name: string;
  product_type: ProductType;
  base_uom: string | null;
  quantity_per: Num;
  scrap_rate: Num;
  gross_quantity: Num;
  extended_quantity: Num;
  has_bom: boolean;
}

export interface BomRequirement {
  product_id: number;
  product_code: string;
  product_name: string;
  product_type: ProductType;
  base_uom: string | null;
  levels: number[];
  total_quantity: Num;
  available: Num;
  shortage: Num;
  is_direct: boolean;
  buildable_units: Num;
  is_bottleneck: boolean;
}

export interface BomTree {
  product_id: number;
  product_code: string;
  product_name: string;
  has_bom: boolean;
  quantity: Num;
  depth: number;
  truncated: boolean;
  lines: BomTreeLine[];
  requirements: BomRequirement[];
  buildable_units: Num;
  bottlenecks: string[];
}

export interface WhereUsedComponent {
  product_id: number;
  product_code: string;
  product_name: string;
  product_type: ProductType;
  available: Num;
  daily_demand: Num;
  independent_demand: Num;
  dependent_demand: Num;
  coverage_days: Num;
  overall_risk: Risk;
  reason: string | null;
  supplier_name: string | null;
}

export interface WhereUsedRow {
  product_id: number;
  product_code: string;
  product_name: string;
  product_type: ProductType;
  level: number;
  paths: string[][];
  quantity_per_unit: Num;
  component_buildable_units: Num;
  available: Num;
  coverage_days: Num;
  risk: Risk;
  component_risk: Risk;
  at_risk: boolean;
}

export interface WhereUsedSupplierComponent extends WhereUsedComponent {
  single_source: boolean;
  exposure_risk: Risk;
}

export interface WhereUsedSupplierProduct {
  product_id: number;
  product_code: string;
  product_name: string;
  product_type: ProductType;
  risk: Risk;
  coverage_days: Num;
  via: string[];
  single_source_via: string[];
  at_risk: boolean;
}

export type WhereUsedReport =
  | { mode: "component"; component: WhereUsedComponent; used_in: WhereUsedRow[]; at_risk_count: number; summary: string }
  | {
      mode: "supplier";
      supplier: { supplier_id: number; supplier_name: string; risk: Risk; lead_time: number; reliability: number };
      components: WhereUsedSupplierComponent[];
      products: WhereUsedSupplierProduct[];
      at_risk_count: number;
      summary: string;
    };

export type ScenarioStatus = "DRAFT" | "QUEUED" | "RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED";
export type ScenarioKind = "SIMULATION" | "DISRUPTION";
export type ScenarioScope = "NETWORK" | "PRODUCT" | "LOCATION" | "SUPPLIER";
export type ScenarioVisibility = "PRIVATE" | "COMPANY";

export interface ScenarioMetrics {
  products_simulated: number;
  products_failed: number;
  products_in_scope: number;
  products_with_stockout: number;
  stockout_probability_avg: Num;
  stockout_probability_max: Num;
  lost_units: Num;
  lost_value: Num;
  inventory_value_avg: Num;
  inventory_value_end: Num;
  cost_total: Num;
  cost_purchasing: Num;
  cost_holding: Num;
  cost_waste: Num;
  emissions_tco2e: Num;
  emissions_products_covered: number;
  emissions_estimate: boolean;
  base_currency: string;
  horizon_days: number;
}

export interface ScenarioProductRow {
  product_code: string;
  product_name: string;
  risk: Risk;
  stockout_probability: Num;
  lost_units: Num;
  lost_value: Num;
  cost_total: Num;
  emissions_tco2e: Num;
}

export interface ScenarioResults {
  metrics: ScenarioMetrics;
  products: ScenarioProductRow[];
  products_total: number;
  products_truncated: boolean;
  notes: string[];
}

export interface Scenario {
  id: number;
  name: string;
  description: string | null;
  created_by: number | null;
  scope: ScenarioScope;
  product_id: number | null;
  location_id: number | null;
  supplier_id: number | null;
  kind: ScenarioKind;
  parameters: Record<string, unknown> | null;
  status: ScenarioStatus;
  progress: number;
  processed_items: number;
  total_items: number;
  attempts: number;
  error: string | null;
  visibility: ScenarioVisibility;
  created_at: string;
  updated_at: string | null;
  queued_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  metrics: ScenarioMetrics | null;
  results?: ScenarioResults | null;
}

export type CompareUnit = "ratio" | "money" | "units" | "tco2e";

export interface ScenarioCompareMetric {
  key: string;
  label: string;
  unit: CompareUnit;
  lower_is_better: boolean | null;
  values: Num[];
  delta: Num[];
  delta_percent: Array<number | null>;
}

export interface ScenarioCompare {
  baseline_id: number;
  base_currency: string;
  scenarios: Array<{ id: number; name: string; kind: ScenarioKind; scope: ScenarioScope; status: ScenarioStatus; finished_at: string | null; products_simulated: number }>;
  metrics: ScenarioCompareMetric[];
  notes: string[];
}

// ---- Analyze & Settings pages: landed cost, ESG, ROI, integrations (mirror api/schemas.py and core/roi.py) ----

export interface LandedCostRow {
  offer_id: number;
  product_id: number;
  product_code: string;
  product_name: string;
  supplier_id: number;
  supplier_name: string;
  origin_country: string | null;
  destination_country: string | null;
  hs_code: string | null;
  currency: string;
  unit_cost: Num;
  freight: Num;
  insurance: Num;
  duty_rate_percent: Num;
  duty: Num;
  other_fees: Num;
  landed_cost: Num;
  flags: string[];
}

export interface DutyRate {
  id: number;
  hs_code_prefix: string;
  origin_country: string;
  destination_country: string;
  rate_percent: Num;
  effective_from: string | null;
  effective_to: string | null;
  note: string | null;
}

export interface DutyRateInput {
  hs_code_prefix: string;
  origin_country: string;
  destination_country: string;
  rate_percent: number;
  effective_from?: string;
  effective_to?: string;
  note?: string;
}

export interface TaxSettings {
  default_destination_country: string | null;
  duty_basis: string;
  base_currency: string;
}

export interface TariffScenarioRequest {
  origin_country: string;
  effective_from?: string;
  destination_country?: string;
  hs_code_prefix?: string;
  location_id?: number;
  increase_percent_points?: number;
  rate_multiplier?: number;
  limit?: number;
}

export interface TariffAlternative {
  supplier_id: number;
  supplier_name: string;
  origin_country: string | null;
  landed_before: Num;
  landed_after: Num;
  saving_per_unit: Num;
  annual_saving: Num;
  lead_time: number;
  reliability: number;
  newly_cheaper: boolean;
  cheaper_after: boolean;
}

export interface TariffScenarioRow {
  product_id: number;
  product_code: string;
  product_name: string;
  supplier_name: string;
  origin_country: string | null;
  hs_code: string | null;
  duty_rate_before: Num;
  duty_rate_after: Num;
  landed_before: Num;
  landed_after: Num;
  delta_per_unit: Num;
  margin_percent_before: number | null;
  margin_percent_after: number | null;
  annual_cost_delta: Num;
  annual_margin_delta: Num;
  flags: string[];
  switch: TariffAlternative | null;
}

export interface TariffScenarioSummary {
  skus_considered: number;
  skus_affected: number;
  skus_incomplete: number;
  skus_without_price: number;
  skus_with_cheaper_alternative: number;
  annual_cost_before: Num;
  annual_cost_after: Num;
  annual_cost_delta: Num;
  annual_margin_before: Num;
  annual_margin_after: Num;
  annual_margin_delta: Num;
  annual_saving_if_switched: Num;
}

export interface TariffScenarioResult {
  base_currency: string;
  origin_country: string;
  origin_country_name: string | null;
  destination_country: string | null;
  duty_basis: string;
  rows: TariffScenarioRow[];
  summary: TariffScenarioSummary;
  truncated: boolean;
  warnings: string[];
}

export interface EmissionRow {
  id: number | null;
  key: string;
  code: string | null;
  name: string;
  total_tco2e: Num;
  spend_based_tco2e: Num;
  transport_tco2e: Num;
  share_percent: Num;
  spend: Num;
  coverage_spend_percent: Num;
  coverage_transport_percent: Num;
  flags: string[];
}

export interface EmissionGap {
  flag: string;
  description: string;
  order_groups: number;
  spend: Num;
}

export interface EmissionTotals {
  total_tco2e: Num;
  spend_based_tco2e: Num;
  transport_tco2e: Num;
  spend: Num;
  coverage_spend_percent: Num;
  coverage_transport_percent: Num;
}

export interface EmissionEstimate {
  base_currency: string;
  from_date: string;
  to_date: string;
  group_by: string;
  period: string;
  detour_factor: Num;
  factors_defined: number;
  orders_considered: number;
  rows: EmissionRow[];
  trend: EmissionRow[];
  totals: EmissionTotals;
  data_gaps: EmissionGap[];
  truncated: boolean;
  method: Record<string, unknown>;
}

export interface EmissionFactor {
  id: number;
  kind: string;
  category: string | null;
  mode: string | null;
  country: string | null;
  currency: string | null;
  factor_year: number | null;
  value: Num;
  unit: string;
  source: string | null;
  valid_from: string | null;
  valid_to: string | null;
  notes: string | null;
}

export interface EmissionFactorInput {
  kind: "SPEND" | "TRANSPORT";
  value: number;
  category?: string;
  currency?: string;
  factor_year?: number;
  mode?: string;
  country?: string;
  source?: string;
  valid_from?: string;
  valid_to?: string;
}

export interface SupplierLane {
  id: number;
  supplier_id: number;
  location_id: number;
  mode: string;
  distance_km: Num;
  notes: string | null;
}

export interface SupplierLaneInput {
  supplier_id: number;
  location_id: number;
  mode: string;
  distance_km?: number;
}

export interface SwitchOption {
  supplier_id: number;
  supplier_name: string;
  supplier_country: string | null;
  is_current: boolean;
  landed_cost: Num;
  total_kgco2e_per_unit: Num;
  transport_mode: string | null;
  distance_km: Num;
  delta_landed_cost: Num;
  delta_kgco2e_per_unit: Num;
  cost_per_tco2e_avoided: Num;
  verdict: string;
  verdict_text: string;
  lead_time_days: number;
  flags: string[];
}

export interface SwitchOptions {
  base_currency: string;
  product_code: string;
  product_name: string;
  unit: string;
  per: string;
  options: SwitchOption[];
}

export type RoiLabel = "estimate" | "measured" | string;
export type RoiUnit = "count" | "money" | "percentage_points" | string;

export interface RoiMetric {
  metric: string;
  title: string;
  value: Num;
  unit: RoiUnit;
  currency: string | null;
  label: RoiLabel;
  method: string;
  available: boolean;
  note: string | null;
}

export interface RoiMonth {
  month: string;
  currency: string;
  snapshot_days: number;
  metrics: Record<string, RoiMetric>;
}

export interface RoiBaseline {
  as_of: string;
  source: string;
  currency: string;
  inventory_value: Num;
  excess_value: Num;
  forecast_wmape: number | null;
}

export interface RoiSummary {
  from: string;
  to: string;
  currency: string;
  baseline: RoiBaseline | null;
  months: RoiMonth[];
  note: string;
}

export interface RoiDetails {
  metric: string;
  title: string;
  month: string;
  label: RoiLabel;
  method: string;
  note: string | null;
  total: number;
  items: Array<Record<string, unknown>>;
  baseline: RoiBaseline | null;
}

export interface IntegrationField {
  name: string;
  label: string;
  description: string;
  required: boolean;
  secret: boolean;
}

export interface IntegrationType {
  type: string;
  label: string;
  description: string;
  available: boolean;
  unavailable_reason: string;
  credential_fields: IntegrationField[];
  option_fields: IntegrationField[];
  entities: Record<string, IntegrationField[]>;
  supports_push: boolean;
}

export type SyncStatus = "RUNNING" | "SUCCEEDED" | "PARTIAL" | "FAILED";

export interface SyncRun {
  id: number;
  integration_id: number;
  status: SyncStatus;
  trigger: "SCHEDULED" | "MANUAL";
  started_at: string;
  finished_at: string | null;
  duration_ms: number | null;
  counts: Record<string, Record<string, number>> | null;
  errors: Array<Record<string, unknown>> | null;
  errors_total: number;
}

export interface IntegrationSettings {
  entities?: string[];
  sync_interval_minutes?: number;
  locations?: string[];
  options?: Record<string, string>;
  mappings?: Record<string, Record<string, string>>;
}

export interface Integration {
  id: number;
  type: string;
  name: string;
  status: "ACTIVE" | "PAUSED";
  settings: IntegrationSettings;
  credential_fields_set: string[];
  credentials_updated_at: string | null;
  last_sync_at: string | null;
  last_run: SyncRun | null;
}

export interface IntegrationTestResult {
  ok: boolean;
  message: string;
}

export interface ShopifyInstall {
  authorize_url: string;
  expires_in: number;
}
