import type {
  ArbOpportunity,
  BrierModelRow,
  DashboardBundle,
  OrderRecord,
  OverviewData,
  PositionRecord,
  WeatherCitySnapshot,
} from './types';

async function fetchJson<T>(url: string): Promise<T> {
  const res = await fetch(url, {
    headers: { Accept: 'application/json' },
  });
  if (!res.ok) {
    throw new Error(`HTTP ${res.status} on ${url}`);
  }
  return (await res.json()) as T;
}

export async function fetchDashboardBundle(): Promise<DashboardBundle> {
  const [overview, weather, arb, orders, positions, brier] = await Promise.all([
    fetchJson<OverviewData>('/api/overview'),
    fetchJson<{ cities: WeatherCitySnapshot[] }>('/api/weather-matrix'),
    fetchJson<{ opportunities: ArbOpportunity[] }>('/api/arb-radar'),
    fetchJson<{ orders: OrderRecord[] }>('/api/orders'),
    fetchJson<{ open: PositionRecord[]; settled: PositionRecord[] }>('/api/positions'),
    fetchJson<{ models: BrierModelRow[] }>('/api/brier-leaderboard'),
  ]);

  return {
    overview,
    cities: weather.cities ?? [],
    arbs: arb.opportunities ?? [],
    orders: orders.orders ?? [],
    openPositions: positions.open ?? [],
    settledPositions: positions.settled ?? [],
    brierModels: brier.models ?? [],
  };
}
