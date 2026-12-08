import type { ArbOpportunity } from '../types';

interface StructuralArbRadarProps {
  opportunities: ArbOpportunity[];
}

export function StructuralArbRadar({ opportunities }: StructuralArbRadarProps) {
  return (
    <section className="rounded border border-[#282A2D] bg-[#1E1F20]">
      <div className="flex items-center justify-between border-b border-[#282A2D] px-4 py-2.5">
        <div>
          <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-[#E3E5E8]">
            Engine 2 // Structural Arbitrage Radar
          </h2>
          <p className="text-[11px] text-[#8E9299]">
            NegRisk Complete-Set Ask Sums &amp; Date-Series Term-Structure Monotonicity Inversions
          </p>
        </div>
        <span className="font-mono text-xs text-[#8E9299]">{opportunities.length} SIGNALS</span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-[#282A2D] bg-[#1A1C1E] font-mono text-[11px] uppercase tracking-wider text-[#8E9299]">
              <th className="px-3 py-2">Type</th>
              <th className="px-3 py-2">Event / Pair</th>
              <th className="px-3 py-2 text-right">Legs</th>
              <th className="px-3 py-2 text-right">Sum Ask</th>
              <th className="px-3 py-2 text-right">Fees</th>
              <th className="px-3 py-2 text-right">Net Edge</th>
              <th className="px-3 py-2 text-right">Atomic Depth</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#282A2D] font-mono tabular-nums">
            {opportunities.length === 0 ? (
              <tr>
                <td colSpan={7} className="px-4 py-6 text-center text-[#8E9299]">
                  No structural arbitrage spreads above fee + 1.5% safety buffer currently active.
                </td>
              </tr>
            ) : (
              opportunities.map((opp) => (
                <tr key={opp.arb_id} className="transition hover:bg-[#282A2D]/40">
                  <td className="px-3 py-2">
                    <span className="rounded border border-[#38BDF8]/30 bg-[#38BDF8]/10 px-1.5 py-0.5 text-[10px] text-[#38BDF8]">
                      {opp.arb_type === 'NEGRISK_COMPLETE_SET' ? 'NEGRISK' : 'TERM-STRUCT'}
                    </span>
                  </td>
                  <td className="px-3 py-2 font-sans text-[#E3E5E8]">
                    <div className="max-w-md truncate">{opp.title}</div>
                    <div className="font-mono text-[10px] text-[#8E9299]">{opp.category}</div>
                  </td>
                  <td className="px-3 py-2 text-right text-[#8E9299]">{opp.legs.length}</td>
                  <td className="px-3 py-2 text-right text-[#E3E5E8]">${opp.sum_ask_cost}</td>
                  <td className="px-3 py-2 text-right text-[#8E9299]">${opp.total_fees_per_set}</td>
                  <td className="px-3 py-2 text-right font-semibold text-[#34D399]">
                    +{(Number(opp.net_edge) * 100).toFixed(2)}%
                  </td>
                  <td className="px-3 py-2 text-right text-[#E3E5E8]">
                    ${opp.max_notional_usd}
                    <div className="text-[10px] text-[#8E9299]">{opp.max_executable_sets} sets</div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
