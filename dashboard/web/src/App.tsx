import { useCallback, useEffect, useState } from 'react';
import { fetchDashboardBundle } from './api';
import { BrierLeaderboard } from './components/BrierLeaderboard';
import { StructuralArbRadar } from './components/StructuralArbRadar';
import { TopBar } from './components/TopBar';
import { TradingLedger } from './components/TradingLedger';
import { WeatherOracleMatrix } from './components/WeatherOracleMatrix';
import type { DashboardBundle, OverviewData } from './types';

const EMPTY_OVERVIEW: OverviewData = {
  mode: 'PAPER',
  equity_usd: '1000.00',
  initial_equity_usd: '1000.00',
  net_pnl_usd: '0.00',
  daily_realized_pnl_usd: '0.00',
  win_rate_pct: '0.00',
  settled_wins: 0,
  settled_losses: 0,
  oracle_brier: null,
  market_brier: null,
  open_exposure_usd: '0.00',
  open_exposure_pct: '0.00',
  open_positions_count: 0,
  open_orders_count: 0,
  geoblock_status: 'UNKNOWN',
  geoblock_country: '',
  ws_health: 'CONNECTING',
  manual_paused: false,
  paused_until_utc: null,
  last_scan_utc: null,
  last_error: '',
  equity_curve: [],
};

export function App() {
  const [bundle, setBundle] = useState<DashboardBundle>({
    overview: EMPTY_OVERVIEW,
    cities: [],
    arbs: [],
    orders: [],
    openPositions: [],
    settledPositions: [],
    brierModels: [],
  });
  const [errorMsg, setErrorMsg] = useState<string>('');
  const [lastSync, setLastSync] = useState<string>('--:--:--');

  const refresh = useCallback(async () => {
    try {
      const next = await fetchDashboardBundle();
      setBundle(next);
      setErrorMsg('');
      const now = new Date();
      setLastSync(now.toISOString().slice(11, 19) + 'Z');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Telemetry fetch failed');
    }
  }, []);

  useEffect(() => {
    void refresh();
    const timer = window.setInterval(() => {
      void refresh();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  return (
    <div className="min-h-screen bg-[#131314] text-[#E3E5E8]">
      <TopBar overview={bundle.overview} lastRefreshLabel={lastSync} onManualRefresh={() => void refresh()} />

      <main className="mx-auto max-w-[1600px] space-y-4 px-4 py-4 sm:px-6">
        {errorMsg && (
          <div className="rounded border border-[#F87171]/40 bg-[#F87171]/10 px-3 py-2 font-mono text-xs text-[#F87171]">
            TELEMETRY WARNING: {errorMsg}
          </div>
        )}

        <WeatherOracleMatrix cities={bundle.cities} />

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
          <div className="xl:col-span-2">
            <StructuralArbRadar opportunities={bundle.arbs} />
          </div>
          <div>
            <BrierLeaderboard models={bundle.brierModels} />
          </div>
        </div>

        <TradingLedger
          orders={bundle.orders}
          openPositions={bundle.openPositions}
          settledPositions={bundle.settledPositions}
        />
      </main>
    </div>
  );
}

export default App;
