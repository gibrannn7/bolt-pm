export interface EquityCurvePoint {
  timestamp_utc: string;
  equity_usd: string;
  open_exposure_usd: string;
  realized_pnl_usd: string;
}

export interface OverviewData {
  mode: string;
  equity_usd: string;
  initial_equity_usd: string;
  net_pnl_usd: string;
  daily_realized_pnl_usd: string;
  win_rate_pct: string;
  settled_wins: number;
  settled_losses: number;
  oracle_brier: string | null;
  market_brier: string | null;
  open_exposure_usd: string;
  open_exposure_pct: string;
  open_positions_count: number;
  open_orders_count: number;
  geoblock_status: string;
  geoblock_country: string;
  ws_health: string;
  manual_paused: boolean;
  paused_until_utc: string | null;
  last_scan_utc: string | null;
  last_error: string;
  equity_curve: EquityCurvePoint[];
}

export interface BucketSnapshot {
  market_id: string;
  label: string;
  fair_prob_yes: string;
  market_mid_yes: string;
  best_bid_yes: string | null;
  best_ask_yes: string | null;
  best_ask_no: string | null;
  maker_edge_yes: string;
  taker_edge_yes: string;
  taker_edge_no: string;
  is_dead_bucket: boolean;
  is_metar_lock_in: boolean;
}

export interface WeatherCitySnapshot {
  station_icao: string;
  target_date: string;
  event_id: string;
  city: string;
  local_time_iso: string;
  unit: string;
  metar_obs_max: string | null;
  metar_latest_temp: string | null;
  metar_obs_time: string | null;
  metar_obs_count: number;
  ensemble_mean: string;
  ensemble_std: string;
  ensemble_members: number;
  hrrr_used: boolean;
  best_bucket_label: string;
  best_market_price: string;
  best_fair_prob: string;
  best_net_edge: string;
  action_signal: 'LOCK-IN' | 'MAKER EDGE' | 'WATCH' | string;
  model_weights: Record<string, string>;
  buckets: BucketSnapshot[];
  updated_at: string;
}

export interface ArbLeg {
  market_id: string;
  question: string;
  asset_id: string;
  protocol_version: string;
  trade_side: string;
  best_ask: string;
  available_shares: string;
  taker_fee_per_share: string;
}

export interface ArbOpportunity {
  arb_id: string;
  arb_type: string;
  event_id: string;
  title: string;
  category: string;
  legs: ArbLeg[];
  sum_ask_cost: string;
  total_fees_per_set: string;
  net_edge: string;
  max_executable_sets: string;
  max_notional_usd: string;
  detected_at: string;
}

export interface OrderRecord {
  order_id: string;
  external_id: string;
  mode: string;
  strategy: string;
  protocol_version: string;
  event_id: string;
  market_id: string;
  station_icao: string | null;
  target_date: string | null;
  bucket_label: string;
  trade_side: string;
  order_type: string;
  limit_price: string;
  fair_prob_at_entry: string;
  shares: string;
  filled_shares: string;
  avg_fill_price: string;
  fee_usd: string;
  status: string;
  created_at: string;
  updated_at: string;
  notes: string;
}

export interface PositionRecord {
  position_id: string;
  mode: string;
  strategy: string;
  event_id: string;
  market_id: string;
  station_icao: string | null;
  target_date: string | null;
  bucket_label: string;
  trade_side: string;
  shares: string;
  avg_entry_price: string;
  total_cost_usd: string;
  entry_fee_usd: string;
  current_fair_prob: string;
  current_mark_price: string;
  status: string;
  settled_payout_usd: string;
  realized_pnl_usd: string;
  settlement_temp: string | null;
  opened_at: string;
  settled_at: string | null;
}

export interface BrierModelRow {
  model_name: string;
  sample_count: number;
  avg_brier: string | null;
  best_brier: string | null;
  worst_brier: string | null;
  last_scored_at: string | null;
}

export interface DashboardBundle {
  overview: OverviewData;
  cities: WeatherCitySnapshot[];
  arbs: ArbOpportunity[];
  orders: OrderRecord[];
  openPositions: PositionRecord[];
  settledPositions: PositionRecord[];
  brierModels: BrierModelRow[];
}
