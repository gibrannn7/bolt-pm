"""Engine 1: Weather Mathematical Oracle (133-member Ensemble + Hard METAR Truncation + Brier Weighting)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import math
from typing import Mapping, Optional
from zoneinfo import ZoneInfo

from src.domain.dtos import (
    BucketValuationDTO,
    EnsembleForecastBundleDTO,
    MetarDailySummaryDTO,
    ModelTrajectorySetDTO,
    OrderBookDTO,
    WeatherOracleResultDTO,
)
from src.domain.entities import (
    ONE,
    ZERO,
    TemperatureBucket,
    WeatherEvent,
    compute_taker_fee_per_share,
)
from src.domain.enums import (
    BucketBoundType,
    MarketCategory,
    OracleActionSignal,
    TemperatureUnit,
)

PROB_QUANT = Decimal("0.0001")
TEMP_QUANT = Decimal("0.01")

# Base prior weights before dynamic Brier adaptation
BASE_MODEL_PRIORS: dict[str, Decimal] = {
    "ecmwf_ifs025": Decimal("0.38"),
    "ecmwf_aifs025": Decimal("0.34"),
    "gfs025": Decimal("0.28"),
    "hrrr": Decimal("0.30"),
}

MIN_MODEL_WEIGHT = Decimal("0.10")
MAX_MODEL_WEIGHT = Decimal("0.60")


def _normal_cdf(x: float, mean: float, sigma: float) -> float:
    if sigma <= 1e-9:
        return 1.0 if x >= mean else 0.0
    z = (x - mean) / (sigma * math.sqrt(2.0))
    return 0.5 * (1.0 + math.erf(z))


def _bucket_gaussian_mass(
    bucket: TemperatureBucket, mean: float, sigma: float
) -> float:
    """Integrate Gaussian kernel N(mean, sigma^2) over bucket's continuous half-integer bounds."""
    low, high = bucket.continuous_bounds()
    p_low = 0.0 if low is None else _normal_cdf(low, mean, sigma)
    p_high = 1.0 if high is None else _normal_cdf(high, mean, sigma)
    return max(0.0, p_high - p_low)


def compute_dynamic_brier_weights(
    available_models: list[str],
    historical_brier: Mapping[str, Decimal],
) -> dict[str, Decimal]:
    """Compute bounded inverse-Brier weights for active forecast models.

    Lower historical Brier score earns higher weight. Falls back gracefully to
    verified atmospheric priors when a model has no historical Brier history yet.
    """
    if not available_models:
        return {}

    raw_scores: dict[str, Decimal] = {}
    has_any_brier = any(m in historical_brier and historical_brier[m] >= ZERO for m in available_models)

    if not has_any_brier:
        for m in available_models:
            raw_scores[m] = BASE_MODEL_PRIORS.get(m, Decimal("0.25"))
    else:
        # Blend historical Brier performance with prior stability floor
        eps = Decimal("0.04")
        # Determine median available brier for unseen models so they start neutral
        seen_vals = [historical_brier[m] for m in available_models if m in historical_brier]
        neutral_brier = sum(seen_vals, ZERO) / Decimal(len(seen_vals))
        for m in available_models:
            brier = historical_brier.get(m, neutral_brier)
            inv = ONE / ((brier + eps) * (brier + eps))
            prior = BASE_MODEL_PRIORS.get(m, Decimal("0.25"))
            # Mild prior anchor for numerical stability
            raw_scores[m] = inv * (Decimal("0.7") + Decimal("0.3") * prior)

    total = sum(raw_scores.values(), ZERO)
    if total <= ZERO:
        eq = (ONE / Decimal(len(available_models))).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
        return {m: eq for m in available_models}

    # Normalize and project onto the bounded simplex [MIN_MODEL_WEIGHT, MAX_MODEL_WEIGHT]
    weights = {m: v / total for m, v in raw_scores.items()}
    if len(weights) >= 2:
        for _ in range(8):
            clamped = {
                m: min(MAX_MODEL_WEIGHT, max(MIN_MODEL_WEIGHT, w))
                for m, w in weights.items()
            }
            diff = ONE - sum(clamped.values(), ZERO)
            if abs(diff) <= Decimal("0.00001"):
                weights = clamped
                break
            if diff > ZERO:
                adjustable = [m for m, w in clamped.items() if w < MAX_MODEL_WEIGHT]
                headroom = sum((MAX_MODEL_WEIGHT - clamped[m] for m in adjustable), ZERO)
                if headroom <= ZERO:
                    weights = clamped
                    break
                for m in adjustable:
                    clamped[m] += diff * ((MAX_MODEL_WEIGHT - clamped[m]) / headroom)
            else:
                adjustable = [m for m, w in clamped.items() if w > MIN_MODEL_WEIGHT]
                slack = sum((clamped[m] - MIN_MODEL_WEIGHT for m in adjustable), ZERO)
                if slack <= ZERO:
                    weights = clamped
                    break
                for m in adjustable:
                    clamped[m] += diff * ((clamped[m] - MIN_MODEL_WEIGHT) / slack)
            weights = clamped

    # Quantize while preserving bounds and exact sum = 1.0000
    quantized: dict[str, Decimal] = {
        m: min(MAX_MODEL_WEIGHT, max(MIN_MODEL_WEIGHT, w.quantize(PROB_QUANT, rounding=ROUND_HALF_UP)))
        for m, w in weights.items()
    }
    residual = ONE - sum(quantized.values(), ZERO)
    if residual != ZERO:
        for m in sorted(quantized.keys(), key=lambda k: quantized[k], reverse=(residual < ZERO)):
            cand = quantized[m] + residual
            if len(quantized) == 1 or (MIN_MODEL_WEIGHT <= cand <= MAX_MODEL_WEIGHT):
                quantized[m] = cand
                break
    return quantized


def compute_multiclass_brier_score(
    predicted_probs: Mapping[str, Decimal],
    winning_bucket_label: str,
) -> Decimal:
    """Compute multi-class Brier score sum_k (p_k - y_k)^2 over mutually exclusive buckets."""
    if not predicted_probs:
        return ONE
    score = ZERO
    for label, prob in predicted_probs.items():
        outcome = ONE if label == winning_bucket_label else ZERO
        diff = prob - outcome
        score += diff * diff
    return score.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


class WeatherOracleEngine:
    """Pure mathematical atmospheric probability & METAR truncation engine (zero I/O)."""

    def __init__(
        self,
        min_maker_edge: Decimal = Decimal("0.08"),
        min_taker_edge: Decimal = Decimal("0.10"),
        min_model_prob: Decimal = Decimal("0.12"),
        dead_bucket_min_no_prob: Decimal = Decimal("0.96"),
        dead_bucket_max_no_ask: Decimal = Decimal("0.92"),
    ) -> None:
        self._min_maker_edge = min_maker_edge
        self._min_taker_edge = min_taker_edge
        self._min_model_prob = min_model_prob
        self._dead_bucket_min_no_prob = dead_bucket_min_no_prob
        self._dead_bucket_max_no_ask = dead_bucket_max_no_ask

    @staticmethod
    def _convert_c_to_unit(temp_c: float, unit: TemperatureUnit) -> float:
        if unit == TemperatureUnit.FAHRENHEIT:
            return (temp_c * 9.0 / 5.0) + 32.0
        return temp_c

    @staticmethod
    def _remaining_day_member_maxes(
        model_set: ModelTrajectorySetDTO,
        target_date_local: object,
        tz: ZoneInfo,
        now_local: datetime,
        unit: TemperatureUnit,
        bias_c: float,
    ) -> list[float]:
        """Extract remaining-day forecast max per member in target station unit."""
        # Allow a 1-hour overlap window for current hour interpolation
        cutoff_local = now_local - timedelta(hours=1)
        valid_indices: list[int] = []
        for idx, dt_utc in enumerate(model_set.timestamps_utc):
            dt_local = dt_utc.astimezone(tz)
            if dt_local.date() != target_date_local:
                continue
            if now_local.date() == target_date_local and dt_local < cutoff_local:
                continue
            if now_local.date() > target_date_local:
                continue
            valid_indices.append(idx)

        if not valid_indices:
            return []

        maxes: list[float] = []
        for series in model_set.member_temps_c:
            vals = [
                series[i]
                for i in valid_indices
                if i < len(series) and series[i] is not None
            ]
            if not vals:
                continue
            max_c = max(v for v in vals if v is not None) + bias_c
            maxes.append(WeatherOracleEngine._convert_c_to_unit(max_c, unit))
        return maxes

    @staticmethod
    def _dead_bucket_floor(
        metar: Optional[MetarDailySummaryDTO],
        unit: TemperatureUnit,
    ) -> Optional[float]:
        """Return hard physical temperature floor below which buckets have exact P = 0.000.

        Accounts for METAR precision and whole-degree settlement rounding margin:
        - With RMK T-group tenths (precision +/-0.1 C = +/-0.18 F): floor = obs_max - margin
        - Without T-group (whole-degree integer report): integer observed max already locks in
          any bucket whose upper bound is strictly less than round(obs_max) - safety_margin.
        """
        if metar is None or metar.observed_max_unit is None:
            return None
        obs = float(metar.observed_max_unit)
        if unit == TemperatureUnit.FAHRENHEIT:
            margin = 0.55 if metar.has_t_group_precision else 0.90
        else:
            margin = 0.55 if metar.has_t_group_precision else 0.55
        return obs - margin

    @staticmethod
    def _is_bucket_dead(
        bucket: TemperatureBucket,
        locked_floor: Optional[float],
    ) -> bool:
        """True if bucket's upper bound is strictly below locked observed daily max."""
        if locked_floor is None:
            return False
        if bucket.bound_type == BucketBoundType.ABOVE_OR_EQUAL:
            return False
        if bucket.upper is None:
            return False
        return float(bucket.upper) < locked_floor

    def _compute_model_bucket_probs(
        self,
        *,
        member_maxes: list[float],
        obs_max_float: Optional[float],
        buckets: tuple[TemperatureBucket, ...],
        dead_flags: list[bool],
        unit: TemperatureUnit,
        is_hrrr: bool,
        day_complete: bool,
    ) -> tuple[list[float], list[float]]:
        """Apply Hard METAR Lower-Bound Truncation and rounding-boundary Gaussian kernel.

        Returns (normalized_bucket_probs, truncated_member_maxes).
        """
        # Hard Physical Lower-Bound Truncation:
        # T_daily_max^(m) = max(T_obs_max_so_far, max_{h >= now} T_forecast^(m)(h))
        truncated: list[float] = []
        if member_maxes:
            for m_val in member_maxes:
                if obs_max_float is not None:
                    truncated.append(max(obs_max_float, m_val))
                else:
                    truncated.append(m_val)
        elif obs_max_float is not None:
            truncated = [obs_max_float]
        else:
            # Degenerate fallback: uniform over non-dead buckets
            n = len(buckets)
            return ([1.0 / n] * n, [])

        # Kernel smoothing sigma:
        # - Accounts for intra-hour inter-METAR peak & 1-degree integer rounding boundary
        # - HRRR is a single deterministic high-res run so gets an explicit physical spread envelope
        if day_complete and obs_max_float is not None:
            sigma = 0.18 if unit == TemperatureUnit.FAHRENHEIT else 0.12
        elif is_hrrr:
            sigma = 1.15 if unit == TemperatureUnit.FAHRENHEIT else 0.65
        else:
            sigma = 0.50 if unit == TemperatureUnit.FAHRENHEIT else 0.28

        raw_probs = [0.0] * len(buckets)
        for t_max in truncated:
            for idx, bucket in enumerate(buckets):
                if dead_flags[idx]:
                    continue
                raw_probs[idx] += _bucket_gaussian_mass(bucket, t_max, sigma)

        # Normalize strictly over surviving (non-dead) buckets
        total = sum(raw_probs)
        if total <= 1e-12:
            # If all mass fell below the locked floor, assign to lowest non-dead bucket
            surviving = [i for i, d in enumerate(dead_flags) if not d]
            if surviving:
                raw_probs[surviving[0]] = 1.0
                total = 1.0
            else:
                raw_probs[-1] = 1.0
                total = 1.0

        norm_probs = [0.0 if dead_flags[i] else (p / total) for i, p in enumerate(raw_probs)]
        return norm_probs, truncated

    def evaluate_event(
        self,
        *,
        weather_event: WeatherEvent,
        metar_summary: Optional[MetarDailySummaryDTO],
        ensemble_bundle: Optional[EnsembleForecastBundleDTO],
        orderbooks_by_asset: Mapping[str, OrderBookDTO],
        historical_brier: Optional[Mapping[str, Decimal]] = None,
        now_utc: Optional[datetime] = None,
    ) -> WeatherOracleResultDTO:
        """Compute full calibrated bucket probability distribution and edge signals."""
        now = now_utc or datetime.now(timezone.utc)
        station = weather_event.station
        unit = weather_event.unit
        tz = ZoneInfo(station.timezone)
        now_local = now.astimezone(tz)
        target_date = weather_event.target_date
        day_complete = now_local.date() > target_date

        # Use METAR only if it matches the event's target calendar date
        active_metar = (
            metar_summary
            if metar_summary is not None and metar_summary.target_date == target_date
            else None
        )
        obs_max_float = (
            float(active_metar.observed_max_unit)
            if active_metar is not None and active_metar.observed_max_unit is not None
            else None
        )
        locked_floor = self._dead_bucket_floor(active_metar, unit)

        buckets = tuple(bm.bucket for bm in weather_event.buckets)
        dead_flags = [self._is_bucket_dead(b, locked_floor) for b in buckets]

        # Evaluate each available physical/AI model independently
        per_model_distributions: dict[str, list[float]] = {}
        all_truncated_samples: list[float] = []
        ensemble_member_count = 0
        hrrr_used = False

        if ensemble_bundle is not None:
            for model_name, model_set in ensemble_bundle.models.items():
                is_hrrr = model_name == "hrrr"
                # Only use HRRR for US stations within same-day / next-day (<=18h) horizon
                if is_hrrr:
                    if not station.is_us:
                        continue
                    hours_to_end_of_day = (
                        datetime(
                            target_date.year,
                            target_date.month,
                            target_date.day,
                            23,
                            59,
                            tzinfo=tz,
                        )
                        - now_local
                    ).total_seconds() / 3600.0
                    if hours_to_end_of_day > 30.0 or hours_to_end_of_day < -2.0:
                        continue

                member_maxes = self._remaining_day_member_maxes(
                    model_set=model_set,
                    target_date_local=target_date,
                    tz=tz,
                    now_local=now_local,
                    unit=unit,
                    bias_c=float(station.bias_c),
                )
                if not member_maxes and obs_max_float is None:
                    continue

                if is_hrrr:
                    hrrr_used = True
                else:
                    ensemble_member_count += len(model_set.member_temps_c)

                model_probs, truncated = self._compute_model_bucket_probs(
                    member_maxes=member_maxes,
                    obs_max_float=obs_max_float,
                    buckets=buckets,
                    dead_flags=dead_flags,
                    unit=unit,
                    is_hrrr=is_hrrr,
                    day_complete=day_complete,
                )
                per_model_distributions[model_name] = model_probs
                if not is_hrrr:
                    all_truncated_samples.extend(truncated)

        # Fallback to pure METAR observation if day is complete and no future forecast hours exist
        if not per_model_distributions and obs_max_float is not None:
            metar_probs, truncated = self._compute_model_bucket_probs(
                member_maxes=[],
                obs_max_float=obs_max_float,
                buckets=buckets,
                dead_flags=dead_flags,
                unit=unit,
                is_hrrr=False,
                day_complete=True,
            )
            per_model_distributions["metar_only"] = metar_probs
            all_truncated_samples.extend(truncated)

        # Compute Dynamic Brier-Score Model Weights
        active_models = list(per_model_distributions.keys())
        model_weights = compute_dynamic_brier_weights(
            available_models=active_models,
            historical_brier=historical_brier or {},
        )

        # Combine weighted probabilities across models
        combined_float = [0.0] * len(buckets)
        for model_name, dist in per_model_distributions.items():
            w = float(model_weights.get(model_name, ZERO))
            for i, p in enumerate(dist):
                combined_float[i] += w * p

        # Hard-zero dead buckets and renormalize strictly to 1.0000
        for i, is_dead in enumerate(dead_flags):
            if is_dead:
                combined_float[i] = 0.0
        total_p = sum(combined_float)
        if total_p <= 1e-12:
            surviving = [i for i, d in enumerate(dead_flags) if not d]
            idx_fallback = surviving[0] if surviving else len(buckets) - 1
            combined_float[idx_fallback] = 1.0
            total_p = 1.0
        combined_float = [p / total_p for p in combined_float]

        # Quantize to Decimal probabilities summing strictly to 1.0000
        fair_probs_dec = self._quantize_prob_vector(combined_float, dead_flags)

        # Summary stats over truncated ensemble trajectories
        if all_truncated_samples:
            mean_val = sum(all_truncated_samples) / len(all_truncated_samples)
            variance = sum((x - mean_val) ** 2 for x in all_truncated_samples) / len(all_truncated_samples)
            std_val = math.sqrt(max(0.0, variance))
        elif obs_max_float is not None:
            mean_val = obs_max_float
            std_val = 0.0
        else:
            mean_val = 0.0
            std_val = 0.0

        ensemble_mean_dec = Decimal(f"{mean_val:.2f}").quantize(TEMP_QUANT, rounding=ROUND_HALF_UP)
        ensemble_std_dec = Decimal(f"{std_val:.2f}").quantize(TEMP_QUANT, rounding=ROUND_HALF_UP)

        # Value each bucket against live CLOB books (with Gamma last_price fallback for valuation display)
        valuations: list[BucketValuationDTO] = []
        best_valuation: Optional[BucketValuationDTO] = None
        best_edge_val = Decimal("-1.0000")
        best_market_px = ZERO
        best_fair_val = ZERO
        best_action = OracleActionSignal.WATCH

        for idx, bm in enumerate(weather_event.buckets):
            mk = bm.market
            fair_yes = fair_probs_dec[idx]
            fair_no = (ONE - fair_yes).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
            is_dead = dead_flags[idx]

            yes_book = orderbooks_by_asset.get(mk.yes_asset.primary_asset_id) or orderbooks_by_asset.get(mk.yes_asset.token_id)
            no_book = orderbooks_by_asset.get(mk.no_asset.primary_asset_id) or orderbooks_by_asset.get(mk.no_asset.token_id)

            best_bid_yes = yes_book.best_bid if yes_book else None
            best_ask_yes = yes_book.best_ask if yes_book else None
            best_ask_no = no_book.best_ask if no_book else None

            # Infer complementary NO ask from YES bid if direct NO book missing
            if best_ask_no is None and best_bid_yes is not None:
                best_ask_no = (ONE - best_bid_yes).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)

            if yes_book and yes_book.midpoint is not None:
                mid_yes = yes_book.midpoint.quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
            elif mk.yes_asset.last_price > ZERO:
                mid_yes = mk.yes_asset.last_price.quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
            else:
                mid_yes = Decimal("0.5000")

            # Maker target quote: 1 tick inside spread if spread > tick, else best_bid (or mid)
            tick = yes_book.tick_size if yes_book else mk.tick_size
            if best_bid_yes is not None and best_ask_yes is not None:
                if (best_ask_yes - best_bid_yes) > tick:
                    maker_quote_yes = best_bid_yes + tick
                else:
                    maker_quote_yes = best_bid_yes
            elif best_bid_yes is not None:
                maker_quote_yes = best_bid_yes
            else:
                maker_quote_yes = mid_yes

            maker_edge_yes = (fair_yes - maker_quote_yes).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)

            if best_ask_yes is not None:
                fee_yes = compute_taker_fee_per_share(best_ask_yes, MarketCategory.WEATHER, mk.fee_rate_bps)
                taker_edge_yes = (fair_yes - best_ask_yes - fee_yes).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
            else:
                taker_edge_yes = Decimal("-1.0000")

            if best_ask_no is not None:
                fee_no = compute_taker_fee_per_share(best_ask_no, MarketCategory.WEATHER, mk.fee_rate_bps)
                taker_edge_no = (fair_no - best_ask_no - fee_no).quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
            else:
                taker_edge_no = Decimal("-1.0000")

            # METAR Lock-In:
            # (a) Dead bucket where market still bids YES -> BUY NO at <= 0.92 with P(NO) >= 0.96
            # (b) Upper/surviving bucket with near-certain lock-in after high METAR obs (fair_yes >= 0.92 & taker_edge >= 0.08)
            is_dead_lock_in = (
                is_dead
                and fair_no >= self._dead_bucket_min_no_prob
                and best_ask_no is not None
                and best_ask_no <= self._dead_bucket_max_no_ask
                and taker_edge_no >= Decimal("0.04")
            )
            is_high_lock_in = (
                active_metar is not None
                and active_metar.observed_max_unit is not None
                and fair_yes >= Decimal("0.90")
                and taker_edge_yes >= self._min_taker_edge
            )
            is_metar_lock_in = is_dead_lock_in or is_high_lock_in

            per_model_map = {
                m_name: Decimal(f"{dist[idx]:.4f}").quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
                for m_name, dist in per_model_distributions.items()
            }

            bv = BucketValuationDTO(
                market=mk,
                bucket=bm.bucket,
                fair_prob_yes=fair_yes,
                fair_prob_no=fair_no,
                market_best_bid_yes=best_bid_yes,
                market_best_ask_yes=best_ask_yes,
                market_best_ask_no=best_ask_no,
                market_mid_yes=mid_yes,
                maker_edge_yes=maker_edge_yes,
                taker_edge_yes=taker_edge_yes,
                taker_edge_no=taker_edge_no,
                is_dead_bucket=is_dead,
                is_metar_lock_in=is_metar_lock_in,
                per_model_probs=per_model_map,
            )
            valuations.append(bv)

            # Track highest actionable edge across the city's buckets
            if is_dead_lock_in:
                cand_edge = taker_edge_no
                cand_mkt = best_ask_no or ZERO
                cand_fair = fair_no
                cand_sig = OracleActionSignal.LOCK_IN
            elif is_high_lock_in:
                cand_edge = taker_edge_yes
                cand_mkt = best_ask_yes or mid_yes
                cand_fair = fair_yes
                cand_sig = OracleActionSignal.LOCK_IN
            elif fair_yes >= self._min_model_prob and maker_edge_yes >= self._min_maker_edge:
                cand_edge = maker_edge_yes
                cand_mkt = maker_quote_yes
                cand_fair = fair_yes
                cand_sig = OracleActionSignal.MAKER_EDGE
            else:
                cand_edge = maker_edge_yes
                cand_mkt = mid_yes
                cand_fair = fair_yes
                cand_sig = OracleActionSignal.WATCH

            # Prioritize LOCK-IN > MAKER EDGE > WATCH, breaking ties by highest net edge
            priority = {
                OracleActionSignal.WATCH: 0,
                OracleActionSignal.MAKER_EDGE: 1,
                OracleActionSignal.LOCK_IN: 2,
            }
            if best_valuation is None or (
                priority[cand_sig],
                cand_edge,
            ) > (priority[best_action], best_edge_val):
                best_valuation = bv
                best_edge_val = cand_edge
                best_market_px = cand_mkt
                best_fair_val = cand_fair
                best_action = cand_sig

        return WeatherOracleResultDTO(
            event_id=weather_event.event.event_id,
            station=station,
            target_date=target_date,
            local_time_iso=now_local.strftime("%Y-%m-%d %H:%M %Z"),
            unit=unit,
            metar_summary=active_metar,
            ensemble_mean_unit=ensemble_mean_dec,
            ensemble_std_unit=ensemble_std_dec,
            ensemble_member_count=ensemble_member_count,
            hrrr_used=hrrr_used,
            model_weights=model_weights,
            bucket_valuations=tuple(valuations),
            best_bucket_label=best_valuation.bucket.label if best_valuation else "N/A",
            best_market_price=best_market_px.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
            best_fair_prob=best_fair_val.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
            best_net_edge=best_edge_val.quantize(PROB_QUANT, rounding=ROUND_HALF_UP),
            action_signal=best_action,
            computed_at_utc=now,
        )

    @staticmethod
    def _quantize_prob_vector(probs: list[float], dead_flags: list[bool]) -> list[Decimal]:
        """Quantize probability vector to 4 decimal places summing strictly to 1.0000."""
        decs = [
            ZERO if dead_flags[i] else Decimal(f"{max(0.0, p):.4f}").quantize(PROB_QUANT, rounding=ROUND_HALF_UP)
            for i, p in enumerate(probs)
        ]
        diff = ONE - sum(decs, ZERO)
        if diff != ZERO:
            # Apply rounding residual to highest-probability non-dead bucket
            surviving = [i for i, d in enumerate(dead_flags) if not d]
            if surviving:
                anchor = max(surviving, key=lambda i: decs[i])
                decs[anchor] = max(ZERO, decs[anchor] + diff)
        return decs
