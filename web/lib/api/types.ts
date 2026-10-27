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