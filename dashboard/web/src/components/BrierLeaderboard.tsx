import type { BrierModelRow } from '../types';

interface BrierLeaderboardProps {
  models: BrierModelRow[];
}

const DISPLAY_NAMES: Record<string, string> = {
  ecmwf_ifs025: 'ECMWF_IFS (51m)',
  ecmwf_aifs025: 'ECMWF_AIFS (51m)',
  gfs025: 'GFS_GEFS (31m)',
  hrrr: 'NCEP_HRRR (US 0-18h)',
  ensemble_oracle: 'ENSEMBLE_ORACLE',
  market_baseline: 'MARKET_BASELINE',
};

export function BrierLeaderboard({ models }: BrierLeaderboardProps) {
  return (
    <section className="rounded border border-[#282A2D] bg-[#1E1F20]">
      <div className="border-b border-[#282A2D] px-4 py-2.5">
        <h2 className="font-mono text-xs font-semibold uppercase tracking-wider text-[#E3E5E8]">
          Model Brier Leaderboard
        </h2>
        <p className="text-[11px] text-[#8E9299]">
          Lower Brier score = superior calibration; drives automatic inverse-Brier ensemble weighting
        </p>
      </div>

      <div className="p-4">
        {models.length === 0 ? (
          <div className="py-6 text-center font-mono text-xs text-[#8E9299]">
            Awaiting first daily METAR settlement to score ECMWF_IFS, ECMWF_AIFS, GFS, and HRRR.
          </div>
        ) : (
          <div className="space-y-3 font-mono text-xs tabular-nums">
            {models.map((m, idx) => {
              const score = m.avg_brier ? Number(m.avg_brier) : 0;
              const barPct = Math.min(100, Math.max(4, score * 100));
              const isBaseline = m.model_name === 'market_baseline';
              const isOracle = m.model_name === 'ensemble_oracle';
              const barColor = isOracle
                ? 'bg-[#34D399]'
                : isBaseline
                ? 'bg-[#F59E0B]'
                : 'bg-[#38BDF8]';

              return (
                <div key={m.model_name} className="space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="text-[#E3E5E8]">
                      #{idx + 1} {DISPLAY_NAMES[m.model_name] ?? m.model_name.toUpperCase()}
                    </span>
                    <span className="text-[#E3E5E8]">
                      {m.avg_brier ?? 'N/A'}
                      <span className="ml-2 text-[10px] text-[#8E9299]">(n={m.sample_count})</span>
                    </span>
                  </div>
                  <div className="h-1.5 w-full overflow-hidden rounded bg-[#131314]">
                    <div className={`h-full ${barColor}`} style={{ width: `${barPct}%` }} />
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
