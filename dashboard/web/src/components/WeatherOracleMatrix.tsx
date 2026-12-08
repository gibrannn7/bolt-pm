import type { WeatherCitySnapshot } from '../types';

interface WeatherOracleMatrixProps {
  cities: WeatherCitySnapshot[];
}

function signalClasses(signal: string): string {
  if (signal === 'LOCK-IN') {
    return 'border-[#34D399]/40 bg-[#34D399]/15 text-[#34D399]';
  }
  if (signal === 'MAKER EDGE') {
    return 'border-[#38BDF8]/40 bg-[#38BDF8]/15 text-[#38BDF8]';
  }
  return 'border-[#282A2D] bg-[#131314] text-[#8E9299]';
}

export function WeatherOracleMatrix({ cities }: WeatherOracleMatrixProps) {
  return (
    <section className="rounded border border-[#282A2D] bg-[#1E1F20]">
      <div className="flex items-center justify-between border-b border-[#282A2D] px-4 py-2.5">
        <div>
          <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-[#E3E5E8]">
            Engine 1 // Live City Weather Oracle Matrix
          </h2>
          <p className="text-[11px] text-[#8E9299]">
            aviationweather.gov METAR Lower-Bound Truncation + 133-Member Open-Meteo Ensemble (IFS + AIFS + GFS + US HRRR)
          </p>
        </div>
        <span className="font-mono text-xs text-[#8E9299]">{cities.length} ACTIVE STATIONS</span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-[#282A2D] bg-[#1A1C1E] font-mono text-[11px] uppercase tracking-wider text-[#8E9299]">
              <th className="px-3 py-2">ICAO / City</th>
              <th className="px-3 py-2">Local Time</th>
              <th className="px-3 py-2 text-right">METAR Obs Max</th>
              <th className="px-3 py-2 text-right">Ensemble Mean +/- SD</th>
              <th className="px-3 py-2">Best Edge Bucket</th>
              <th className="px-3 py-2 text-right">Market vs Fair</th>
              <th className="px-3 py-2 text-right">Net Edge</th>
              <th className="px-3 py-2 text-right">Action</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[#282A2D] font-mono tabular-nums">
            {cities.length === 0 ? (
              <tr>
                <td colSpan={8} className="px-4 py-8 text-center text-[#8E9299]">
                  No active weather snapshots persisted yet. Start bolt_pm_engine to populate live METAR and 133-member ensemble matrices.
                </td>
              </tr>
            ) : (
              cities.map((c) => {
                const edgeNum = Number(c.best_net_edge);
                const edgeColor =
                  edgeNum >= 0.08
                    ? 'text-[#34D399]'
                    : edgeNum > 0
                    ? 'text-[#F59E0B]'
                    : 'text-[#8E9299]';
                return (
                  <tr
                    key={`${c.station_icao}-${c.target_date}`}
                    className="transition hover:bg-[#282A2D]/40"
                  >
                    <td className="px-3 py-2.5">
                      <div className="font-semibold text-[#E3E5E8]">{c.station_icao}</div>
                      <div className="font-sans text-[11px] text-[#8E9299]">
                        {c.city} ({c.target_date})
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-[#8E9299]">{c.local_time_iso}</td>
                    <td className="px-3 py-2.5 text-right text-[#E3E5E8]">
                      {c.metar_obs_max !== null ? `${c.metar_obs_max} ${c.unit}` : 'PENDING'}
                      <div className="text-[10px] text-[#8E9299]">{c.metar_obs_count} obs</div>
                    </td>
                    <td className="px-3 py-2.5 text-right text-[#E3E5E8]">
                      {c.ensemble_mean} +/- {c.ensemble_std} {c.unit}
                      <div className="text-[10px] text-[#8E9299]">
                        {c.ensemble_members}m{c.hrrr_used ? ' + HRRR' : ''}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 text-[#E3E5E8]">{c.best_bucket_label}</td>
                    <td className="px-3 py-2.5 text-right">
                      <span className="text-[#8E9299]">{(Number(c.best_market_price) * 100).toFixed(1)}%</span>
                      <span className="mx-1 text-[#8E9299]">/</span>
                      <span className="text-[#E3E5E8]">{(Number(c.best_fair_prob) * 100).toFixed(1)}%</span>
                    </td>
                    <td className={`px-3 py-2.5 text-right font-semibold ${edgeColor}`}>
                      {edgeNum >= 0 ? '+' : ''}
                      {(edgeNum * 100).toFixed(2)}%
                    </td>
                    <td className="px-3 py-2.5 text-right">
                      <span
                        className={`inline-block rounded border px-2 py-0.5 text-[11px] font-semibold ${signalClasses(
                          c.action_signal
                        )}`}
                      >
                        {c.action_signal}
                      </span>
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
    </section>
  );
}
