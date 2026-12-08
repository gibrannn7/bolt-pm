import { useState } from 'react';
import type { OrderRecord, PositionRecord } from '../types';

interface TradingLedgerProps {
  orders: OrderRecord[];
  openPositions: PositionRecord[];
  settledPositions: PositionRecord[];
}

type TabKey = 'orders' | 'open' | 'settled';

export function TradingLedger({
  orders,
  openPositions,
  settledPositions,
}: TradingLedgerProps) {
  const [tab, setTab] = useState<TabKey>('open');

  return (
    <section className="rounded border border-[#282A2D] bg-[#1E1F20]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#282A2D] px-4 py-2">
        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-[#E3E5E8]">
          Execution &amp; Settlement Ledger
        </h2>
        <div className="flex gap-1 font-mono text-[11px]">
          <button
            type="button"
            onClick={() => setTab('open')}
            className={`rounded px-2.5 py-1 transition ${
              tab === 'open'
                ? 'bg-[#282A2D] text-[#E3E5E8]'
                : 'text-[#8E9299] hover:text-[#E3E5E8]'
            }`}
          >
            ACTIVE POSITIONS ({openPositions.length})
          </button>
          <button
            type="button"
            onClick={() => setTab('orders')}
            className={`rounded px-2.5 py-1 transition ${
              tab === 'orders'
                ? 'bg-[#282A2D] text-[#E3E5E8]'
                : 'text-[#8E9299] hover:text-[#E3E5E8]'
            }`}
          >
            ORDERS ({orders.length})
          </button>
          <button
            type="button"
            onClick={() => setTab('settled')}
            className={`rounded px-2.5 py-1 transition ${
              tab === 'settled'
                ? 'bg-[#282A2D] text-[#E3E5E8]'
                : 'text-[#8E9299] hover:text-[#E3E5E8]'
            }`}
          >
            SETTLED ({settledPositions.length})
          </button>
        </div>
      </div>

      <div className="overflow-x-auto">
        {tab === 'orders' && (
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[#282A2D] bg-[#1A1C1E] font-mono text-[11px] uppercase tracking-wider text-[#8E9299]">
                <th className="px-3 py-2">Order ID</th>
                <th className="px-3 py-2">Target / Bucket</th>
                <th className="px-3 py-2">Side / Type</th>
                <th className="px-3 py-2 text-right">Limit</th>
                <th className="px-3 py-2 text-right">Filled / Shares</th>
                <th className="px-3 py-2 text-right">Fee</th>
                <th className="px-3 py-2 text-right">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#282A2D] font-mono tabular-nums">
              {orders.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-[#8E9299]">
                    No orders recorded.
                  </td>
                </tr>
              ) : (
                orders.map((o) => (
                  <tr key={o.order_id} className="hover:bg-[#282A2D]/30">
                    <td className="px-3 py-2 text-[#8E9299]">
                      <div>{o.order_id}</div>
                      <div className="text-[10px]">{o.protocol_version}</div>
                    </td>
                    <td className="px-3 py-2 text-[#E3E5E8]">
                      <div>{o.station_icao ?? o.event_id}</div>
                      <div className="text-[10px] text-[#8E9299]">{o.bucket_label}</div>
                    </td>
                    <td className="px-3 py-2">
                      <span className="text-[#E3E5E8]">{o.trade_side}</span>
                      <span className="ml-1.5 text-[10px] text-[#8E9299]">{o.order_type}</span>
                    </td>
                    <td className="px-3 py-2 text-right text-[#E3E5E8]">${o.limit_price}</td>
                    <td className="px-3 py-2 text-right text-[#E3E5E8]">
                      {o.filled_shares} / {o.shares}
                    </td>
                    <td className="px-3 py-2 text-right text-[#8E9299]">${o.fee_usd}</td>
                    <td className="px-3 py-2 text-right text-[#38BDF8]">{o.status}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        )}

        {tab === 'open' && (
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[#282A2D] bg-[#1A1C1E] font-mono text-[11px] uppercase tracking-wider text-[#8E9299]">
                <th className="px-3 py-2">Station / Date</th>
                <th className="px-3 py-2">Bucket</th>
                <th className="px-3 py-2">Side / Strategy</th>
                <th className="px-3 py-2 text-right">Shares</th>
                <th className="px-3 py-2 text-right">Avg Entry</th>
                <th className="px-3 py-2 text-right">Cost Basis</th>
                <th className="px-3 py-2 text-right">Oracle Fair</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#282A2D] font-mono tabular-nums">
              {openPositions.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-[#8E9299]">
                    No active open positions.
                  </td>
                </tr>
              ) : (
                openPositions.map((p) => (
                  <tr key={p.position_id} className="hover:bg-[#282A2D]/30">
                    <td className="px-3 py-2 text-[#E3E5E8]">
                      <div>{p.station_icao ?? p.event_id}</div>
                      <div className="text-[10px] text-[#8E9299]">{p.target_date ?? 'N/A'}</div>
                    </td>
                    <td className="px-3 py-2 text-[#E3E5E8]">{p.bucket_label}</td>
                    <td className="px-3 py-2">
                      <div className="text-[#E3E5E8]">{p.trade_side}</div>
                      <div className="text-[10px] text-[#8E9299]">{p.strategy}</div>
                    </td>
                    <td className="px-3 py-2 text-right text-[#E3E5E8]">{p.shares}</td>
                    <td className="px-3 py-2 text-right text-[#E3E5E8]">${p.avg_entry_price}</td>
                    <td className="px-3 py-2 text-right text-[#E3E5E8]">${p.total_cost_usd}</td>
                    <td className="px-3 py-2 text-right text-[#34D399]">
                      {(Number(p.current_fair_prob) * 100).toFixed(1)}%
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        )}

        {tab === 'settled' && (
          <table className="w-full border-collapse text-left text-xs">
            <thead>
              <tr className="border-b border-[#282A2D] bg-[#1A1C1E] font-mono text-[11px] uppercase tracking-wider text-[#8E9299]">
                <th className="px-3 py-2">Station / Date</th>
                <th className="px-3 py-2">Bucket / Side</th>
                <th className="px-3 py-2 text-right">Settled METAR</th>
                <th className="px-3 py-2 text-right">Cost</th>
                <th className="px-3 py-2 text-right">Payout</th>
                <th className="px-3 py-2 text-right">Realized PnL</th>
                <th className="px-3 py-2 text-right">Outcome</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#282A2D] font-mono tabular-nums">
              {settledPositions.length === 0 ? (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-[#8E9299]">
                    No settled positions yet.
                  </td>
                </tr>
              ) : (
                settledPositions.map((p) => {
                  const pnl = Number(p.realized_pnl_usd);
                  return (
                    <tr key={p.position_id} className="hover:bg-[#282A2D]/30">
                      <td className="px-3 py-2 text-[#E3E5E8]">
                        <div>{p.station_icao ?? p.event_id}</div>
                        <div className="text-[10px] text-[#8E9299]">{p.target_date ?? 'N/A'}</div>
                      </td>
                      <td className="px-3 py-2 text-[#E3E5E8]">
                        <div>{p.bucket_label}</div>
                        <div className="text-[10px] text-[#8E9299]">{p.trade_side}</div>
                      </td>
                      <td className="px-3 py-2 text-right text-[#8E9299]">
                        {p.settlement_temp ?? 'N/A'}
                      </td>
                      <td className="px-3 py-2 text-right text-[#8E9299]">${p.total_cost_usd}</td>
                      <td className="px-3 py-2 text-right text-[#E3E5E8]">${p.settled_payout_usd}</td>
                      <td
                        className={`px-3 py-2 text-right font-semibold ${
                          pnl >= 0 ? 'text-[#34D399]' : 'text-[#F87171]'
                        }`}
                      >
                        {pnl >= 0 ? '+' : ''}${p.realized_pnl_usd}
                      </td>
                      <td className="px-3 py-2 text-right">
                        <span
                          className={`rounded border px-1.5 py-0.5 text-[10px] ${
                            p.status === 'SETTLED_WIN'
                              ? 'border-[#34D399]/30 bg-[#34D399]/10 text-[#34D399]'
                              : 'border-[#F87171]/30 bg-[#F87171]/10 text-[#F87171]'
                          }`}
                        >
                          {p.status === 'SETTLED_WIN' ? 'WIN' : 'LOSS'}
                        </span>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        )}
      </div>
    </section>
  );
}
