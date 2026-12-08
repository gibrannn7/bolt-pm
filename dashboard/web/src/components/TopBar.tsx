import type { OverviewData } from '../types';

interface TopBarProps {
  overview: OverviewData;
  lastRefreshLabel: string;
  onManualRefresh: () => void;
}

function badgeTone(status: string): string {
  const upper = status.toUpperCase();
  if (upper === 'CLEAR' || upper === 'POLLING_OK' || upper === 'OK' || upper === 'LIVE') {
    return 'border-[#34D399]/30 bg-[#34D399]/10 text-[#34D399]';
  }
  if (upper === 'PAPER' || upper === 'INITIALIZING' || upper === 'WAITING_FOR_ENGINE') {
    return 'border-[#38BDF8]/30 bg-[#38BDF8]/10 text-[#38BDF8]';
  }
  if (upper === 'PAUSED' || upper === 'DRAWDOWN_PAUSED' || upper === 'UNREACHABLE') {
    return 'border-[#F59E0B]/30 bg-[#F59E0B]/10 text-[#F59E0B]';
  }
  return 'border-[#F87171]/30 bg-[#F87171]/10 text-[#F87171]';
}

export function TopBar({ overview, lastRefreshLabel, onManualRefresh }: TopBarProps) {
  const netPnlNum = Number(overview.net_pnl_usd);
  const pnlColor = netPnlNum > 0 ? 'text-[#34D399]' : netPnlNum < 0 ? 'text-[#F87171]' : 'text-[#E3E5E8]';
  const brierText =
    overview.oracle_brier && overview.market_brier
      ? `${overview.oracle_brier} vs ${overview.market_brier}`
      : overview.oracle_brier ?? 'N/A';

  return (
    <header className="border-b border-[#282A2D] bg-[#1A1C1E]">
      <div className="mx-auto max-w-[1600px] px-4 py-3 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#282A2D] pb-3">
          <div className="flex items-center gap-3">
            <div className="h-2.5 w-2.5 rounded-full bg-[#34D399]" />
            <div>
              <div className="flex items-center gap-2">
                <h1 className="font-mono text-sm font-semibold tracking-wider text-[#E3E5E8]">
                  BOLT-PM v1.0
                </h1>
                <span className="text-xs text-[#8E9299]">
                  POLYMARKET MATHEMATICAL ORACLE &amp; STRUCTURAL ARB
                </span>
              </div>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2 font-mono text-xs">
            <span className={`rounded border px-2 py-0.5 font-semibold ${badgeTone(overview.mode)}`}>
              MODE: {overview.mode}
            </span>
            <span className={`rounded border px-2 py-0.5 ${badgeTone(overview.geoblock_status)}`}>
              GEO: {overview.geoblock_status}
              {overview.geoblock_country ? ` (${overview.geoblock_country})` : ''}
            </span>
            <span className={`rounded border px-2 py-0.5 ${badgeTone(overview.ws_health)}`}>
              FEED: {overview.ws_health}
            </span>
            {overview.manual_paused && (
              <span className="rounded border border-[#F59E0B]/40 bg-[#F59E0B]/15 px-2 py-0.5 text-[#F59E0B]">
                PAUSED
              </span>
            )}
            <button
              type="button"
              onClick={onManualRefresh}
              className="rounded border border-[#282A2D] bg-[#131314] px-2.5 py-0.5 text-[#8E9299] transition hover:border-[#38BDF8]/50 hover:text-[#E3E5E8]"
            >
              SYNC {lastRefreshLabel}
            </button>
          </div>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          <div className="rounded border border-[#282A2D] bg-[#131314] px-3 py-2">
            <div className="text-[11px] uppercase tracking-wider text-[#8E9299]">Equity (pUSD/USDC)</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-[#E3E5E8]">
              ${overview.equity_usd}
            </div>
          </div>

          <div className="rounded border border-[#282A2D] bg-[#131314] px-3 py-2">
            <div className="text-[11px] uppercase tracking-wider text-[#8E9299]">Net Settled PnL</div>
            <div className={`mt-0.5 font-mono text-lg font-semibold tabular-nums ${pnlColor}`}>
              {netPnlNum >= 0 ? '+' : ''}${overview.net_pnl_usd}
            </div>
          </div>

          <div className="rounded border border-[#282A2D] bg-[#131314] px-3 py-2">
            <div className="text-[11px] uppercase tracking-wider text-[#8E9299]">Win Rate</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-[#E3E5E8]">
              {overview.win_rate_pct}%
              <span className="ml-1.5 text-xs font-normal text-[#8E9299]">
                ({overview.settled_wins}W / {overview.settled_losses}L)
              </span>
            </div>
          </div>

          <div className="rounded border border-[#282A2D] bg-[#131314] px-3 py-2">
            <div className="text-[11px] uppercase tracking-wider text-[#8E9299]">
              Brier (Oracle vs Mkt)
            </div>
            <div className="mt-0.5 font-mono text-base font-semibold tabular-nums text-[#38BDF8]">
              {brierText}
            </div>
          </div>

          <div className="rounded border border-[#282A2D] bg-[#131314] px-3 py-2">
            <div className="text-[11px] uppercase tracking-wider text-[#8E9299]">Open Exposure</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-[#E3E5E8]">
              {overview.open_exposure_pct}%
              <span className="ml-1.5 text-xs font-normal text-[#8E9299]">
                (${overview.open_exposure_usd})
              </span>
            </div>
          </div>

          <div className="rounded border border-[#282A2D] bg-[#131314] px-3 py-2">
            <div className="text-[11px] uppercase tracking-wider text-[#8E9299]">Active Book</div>
            <div className="mt-0.5 font-mono text-lg font-semibold tabular-nums text-[#E3E5E8]">
              {overview.open_positions_count} POS
              <span className="ml-1.5 text-xs font-normal text-[#8E9299]">
                / {overview.open_orders_count} ORD
              </span>
            </div>
          </div>
        </div>
      </div>
    </header>
  );
}
