"""Polymarket Gamma API market discovery client (V1 and Protocol V2 aware)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import json
import logging
from typing import Any, Optional

import httpx

from src.domain.entities import (
    ZERO,
    MarketOutcomeAsset,
    PolymarketEvent,
    PolymarketMarket,
)
from src.domain.enums import MarketCategory, ProtocolVersion
from src.domain.interfaces import IGammaClient

logger = logging.getLogger(__name__)

_WEATHER_KEYWORDS = (
    "highest temperature",
    "high temperature",
    "daily temperature",
    "temperature in ",
    "temp in ",
    "degrees f",
    "degrees c",
)


def _parse_json_list(raw: Any) -> list[Any]:
    """Parse Gamma fields that may arrive as JSON-encoded strings or native lists."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def _to_decimal(val: Any, default: Decimal = ZERO) -> Decimal:
    if val is None or val == "":
        return default
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return default


def _parse_iso_dt(raw: Any) -> Optional[datetime]:
    if not raw:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _classify_category(title: str, slug: str, tags: tuple[str, ...]) -> MarketCategory:
    combined = f"{title} {slug} {' '.join(tags)}".lower()
    if any(k in combined for k in ("weather", "temperature", "rainfall", "snowfall", "hurricane")):
        return MarketCategory.WEATHER
    if any(
        k in combined
        for k in (
            "geopolit",
            "election",
            "president",
            "ceasefire",
            "nato",
            "ukraine",
            "israel",
            "iran",
            "china",
            "taiwan",
            "treaty",
            "sanction",
            "war",
            "prime minister",
        )
    ):
        return MarketCategory.GEOPOLITICS
    if any(
        k in combined
        for k in ("fed ", "fomc", "cpi", "inflation", "gdp", "recession", "unemployment", "interest rate", "economics")
    ):
        return MarketCategory.ECONOMICS
    if any(
        k in combined
        for k in ("stock", "s&p", "nasdaq", "nvda", "earnings", "ipo", "treasury", "yield", "finance")
    ):
        return MarketCategory.FINANCE
    if any(
        k in combined
        for k in ("bitcoin", "btc", "ethereum", "eth", "solana", "sol", "crypto", "etf")
    ):
        return MarketCategory.CRYPTO
    return MarketCategory.OTHER


def _detect_protocol_version(raw_market: dict[str, Any], position_ids: list[Any]) -> tuple[ProtocolVersion, str]:
    """Detect Polymarket Protocol V2 (ExchangeV3 / positionIds / pUSD) vs legacy V1."""
    version_hint = str(
        raw_market.get("protocolVersion")
        or raw_market.get("contractVersion")
        or raw_market.get("exchangeVersion")
        or ""
    ).strip().lower()
    collateral = str(
        raw_market.get("collateralSymbol")
        or raw_market.get("collateralToken")
        or ""
    ).strip()

    is_v2 = (
        len(position_ids) >= 2
        or version_hint in ("2", "v2", "exchangev3", "v3")
        or "pusd" in collateral.lower()
    )
    if is_v2:
        return ProtocolVersion.V2, "pUSD"
    return ProtocolVersion.V1, "USDC"


def parse_gamma_market(
    raw_market: dict[str, Any],
    event_id: str,
    event_category: MarketCategory,
    event_neg_risk: bool,
) -> Optional[PolymarketMarket]:
    """Parse a raw Gamma market dict into a domain PolymarketMarket."""
    outcomes = [str(o) for o in _parse_json_list(raw_market.get("outcomes"))]
    prices = [_to_decimal(p) for p in _parse_json_list(raw_market.get("outcomePrices"))]
    clob_token_ids = [str(t) for t in _parse_json_list(raw_market.get("clobTokenIds"))]
    position_ids = [str(p) for p in _parse_json_list(raw_market.get("positionIds"))]

    # Binary Yes/No markets require 2 outcomes and at least 2 identifiers (V1 or V2)
    if len(outcomes) < 2:
        outcomes = ["Yes", "No"]
    if len(clob_token_ids) < 2 and len(position_ids) < 2:
        return None

    yes_idx, no_idx = 0, 1
    for idx, name in enumerate(outcomes):
        lowered = name.strip().lower()
        if lowered == "yes":
            yes_idx = idx
        elif lowered == "no":
            no_idx = idx

    protocol_version, collateral_symbol = _detect_protocol_version(raw_market, position_ids)

    def _safe_idx(seq: list[Any], idx: int, default: Any) -> Any:
        return seq[idx] if 0 <= idx < len(seq) else default

    yes_token = str(_safe_idx(clob_token_ids, yes_idx, _safe_idx(position_ids, yes_idx, "")))
    no_token = str(_safe_idx(clob_token_ids, no_idx, _safe_idx(position_ids, no_idx, "")))
    yes_pos = str(_safe_idx(position_ids, yes_idx, "")) or None
    no_pos = str(_safe_idx(position_ids, no_idx, "")) or None

    yes_price = _safe_idx(prices, yes_idx, ZERO)
    no_price = _safe_idx(prices, no_idx, ZERO)

    yes_asset = MarketOutcomeAsset(
        outcome="Yes",
        token_id=yes_token,
        position_id=yes_pos,
        protocol_version=protocol_version,
        last_price=yes_price,
    )
    no_asset = MarketOutcomeAsset(
        outcome="No",
        token_id=no_token,
        position_id=no_pos,
        protocol_version=protocol_version,
        last_price=no_price,
    )

    winning_outcome: Optional[str] = None
    if bool(raw_market.get("closed")):
        if yes_price >= Decimal("0.99"):
            winning_outcome = "Yes"
        elif no_price >= Decimal("0.99"):
            winning_outcome = "No"
        elif raw_market.get("resolvedOutcome"):
            winning_outcome = str(raw_market["resolvedOutcome"])

    fee_bps: Optional[int] = None
    raw_fee = raw_market.get("takerBaseFee")
    if raw_fee is None:
        raw_fee = raw_market.get("feeRateBps")
    if raw_fee is not None and raw_fee != "":
        try:
            fee_bps = int(float(raw_fee))
        except (ValueError, TypeError):
            fee_bps = None
    elif raw_market.get("feesEnabled") is False:
        fee_bps = 0

    tick_size = _to_decimal(
        raw_market.get("orderPriceMinTickSize") or raw_market.get("minimumTickSize"),
        Decimal("0.01"),
    )
    if tick_size <= ZERO:
        tick_size = Decimal("0.01")

    min_order_size = _to_decimal(
        raw_market.get("orderMinSize") or raw_market.get("minimumOrderSize"),
        Decimal("5"),
    )
    if min_order_size <= ZERO:
        min_order_size = Decimal("5")

    return PolymarketMarket(
        market_id=str(raw_market.get("id", "")),
        condition_id=str(raw_market.get("conditionId", "")),
        event_id=event_id,
        question=str(raw_market.get("question", "") or ""),
        group_item_title=str(raw_market.get("groupItemTitle", "") or ""),
        description=str(raw_market.get("description", "") or ""),
        category=event_category,
        end_date_utc=_parse_iso_dt(raw_market.get("endDate") or raw_market.get("endDateIso")),
        active=bool(raw_market.get("active", True)),
        closed=bool(raw_market.get("closed", False)),
        neg_risk=bool(raw_market.get("negRisk", event_neg_risk)),
        protocol_version=protocol_version,
        collateral_symbol=collateral_symbol,
        yes_asset=yes_asset,
        no_asset=no_asset,
        tick_size=tick_size,
        min_order_size=min_order_size,
        fee_rate_bps=fee_bps,
        winning_outcome=winning_outcome,
    )


def parse_gamma_event(raw_event: dict[str, Any]) -> PolymarketEvent:
    """Parse a raw Gamma event dict and its nested markets into PolymarketEvent."""
    event_id = str(raw_event.get("id", ""))
    slug = str(raw_event.get("slug", "") or "")
    title = str(raw_event.get("title", "") or "")
    description = str(raw_event.get("description", "") or "")
    neg_risk = bool(raw_event.get("negRisk", False))

    raw_tags = raw_event.get("tags") or []
    tags_list: list[str] = []
    for tag in raw_tags:
        if isinstance(tag, dict):
            slug_val = tag.get("slug") or tag.get("label") or ""
            if slug_val:
                tags_list.append(str(slug_val).lower())
        elif isinstance(tag, str):
            tags_list.append(tag.lower())
    tags = tuple(tags_list)
    category = _classify_category(title, slug, tags)

    parsed_markets: list[PolymarketMarket] = []
    for raw_mk in raw_event.get("markets") or []:
        if not isinstance(raw_mk, dict):
            continue
        # Inherit event description if sub-market description is empty
        if not raw_mk.get("description") and description:
            raw_mk = {**raw_mk, "description": description}
        mk = parse_gamma_market(raw_mk, event_id=event_id, event_category=category, event_neg_risk=neg_risk)
        if mk is not None:
            parsed_markets.append(mk)

    return PolymarketEvent(
        event_id=event_id,
        slug=slug,
        title=title,
        description=description,
        category=category,
        neg_risk=neg_risk,
        active=bool(raw_event.get("active", True)),
        closed=bool(raw_event.get("closed", False)),
        end_date_utc=_parse_iso_dt(raw_event.get("endDate")),
        markets=tuple(parsed_markets),
        tags=tags,
    )


class PolymarketGammaClient(IGammaClient):
    """Async paginated Gamma API client with polite rate limiting and retries."""

    def __init__(
        self,
        base_url: str = "https://gamma-api.polymarket.com",
        timeout_sec: float = 20.0,
        page_delay_sec: float = 0.35,
        max_pages: int = 5,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout_sec = timeout_sec
        self._page_delay_sec = page_delay_sec
        self._max_pages = max_pages
        self._http_client = http_client

    async def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._timeout_sec,
            headers={"User-Agent": "BOLT-PM/1.0"},
        )
        try:
            url = f"{self._base_url}{path}"
            last_exc: Optional[Exception] = None
            for attempt in range(3):
                try:
                    resp = await client.get(url, params=params)
                    if resp.status_code == 429 or resp.status_code >= 500:
                        wait = 0.75 * (attempt + 1)
                        logger.warning("Gamma HTTP %s on %s; retrying in %.2fs", resp.status_code, path, wait)
                        await asyncio.sleep(wait)
                        continue
                    resp.raise_for_status()
                    return resp.json()
                except httpx.HTTPError as exc:
                    last_exc = exc
                    if attempt < 2:
                        await asyncio.sleep(0.5 * (attempt + 1))
            if last_exc:
                raise last_exc
            return []
        finally:
            if close_after:
                await client.aclose()

    async def _fetch_paginated_events(
        self, base_params: dict[str, Any], limit: int = 100
    ) -> list[PolymarketEvent]:
        events: list[PolymarketEvent] = []
        seen_ids: set[str] = set()
        for page in range(self._max_pages):
            params = {**base_params, "limit": limit, "offset": page * limit}
            raw_list = await self._get_json("/events", params=params)
            if not isinstance(raw_list, list) or not raw_list:
                break
            for item in raw_list:
                if not isinstance(item, dict):
                    continue
                ev = parse_gamma_event(item)
                if ev.event_id and ev.event_id not in seen_ids:
                    seen_ids.add(ev.event_id)
                    events.append(ev)
            if len(raw_list) < limit:
                break
            if self._page_delay_sec > 0:
                await asyncio.sleep(self._page_delay_sec)
        return events

    @staticmethod
    def _is_temperature_event(event: PolymarketEvent) -> bool:
        text = f"{event.title} {event.slug}".lower()
        if any(kw in text for kw in _WEATHER_KEYWORDS):
            return True
        if event.category == MarketCategory.WEATHER and len(event.markets) >= 3:
            sample_q = " ".join(m.question.lower() for m in event.markets[:3])
            if "temperature" in sample_q or "°f" in sample_q or "°c" in sample_q:
                return True
        return False

    async def fetch_active_weather_events(self) -> list[PolymarketEvent]:
        discovered: dict[str, PolymarketEvent] = {}
        for tag_slug in ("weather", "temperature"):
            try:
                batch = await self._fetch_paginated_events(
                    {"active": "true", "closed": "false", "tag_slug": tag_slug},
                    limit=100,
                )
                for ev in batch:
                    if self._is_temperature_event(ev):
                        discovered[ev.event_id] = ev
            except Exception as exc:
                err_detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                logger.warning("Gamma weather tag '%s' query failed: %s", tag_slug, err_detail)

        # Fallback broad active scan if tag query returned nothing
        if not discovered:
            try:
                broad = await self._fetch_paginated_events(
                    {"active": "true", "closed": "false", "order": "volume", "ascending": "false"},
                    limit=100,
                )
                for ev in broad:
                    if self._is_temperature_event(ev):
                        discovered[ev.event_id] = ev
            except Exception as exc:
                err_detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                logger.warning("Gamma broad weather scan failed: %s", err_detail)

        logger.info("Gamma discovered %d active weather temperature events", len(discovered))
        return list(discovered.values())

    async def fetch_active_arb_events(self) -> list[PolymarketEvent]:
        discovered: dict[str, PolymarketEvent] = {}
        target_tags = ("geopolitics", "economics", "finance", "crypto", "weather")
        for tag_slug in target_tags:
            try:
                batch = await self._fetch_paginated_events(
                    {
                        "active": "true",
                        "closed": "false",
                        "tag_slug": tag_slug,
                        "order": "volume",
                        "ascending": "false",
                    },
                    limit=50,
                )
                for ev in batch:
                    if len(ev.markets) >= 2:
                        discovered[ev.event_id] = ev
            except Exception as exc:
                err_detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                logger.warning("Gamma arb tag '%s' query failed: %s", tag_slug, err_detail)
        logger.info("Gamma discovered %d multi-market events for structural arb scanning", len(discovered))
        return list(discovered.values())

    async def fetch_resolved_weather_events(self, days: int = 14) -> list[PolymarketEvent]:
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        events = await self._fetch_paginated_events(
            {
                "closed": "true",
                "tag_slug": "weather",
                "order": "endDate",
                "ascending": "false",
            },
            limit=100,
        )
        filtered: list[PolymarketEvent] = []
        for ev in events:
            if not self._is_temperature_event(ev):
                continue
            if ev.end_date_utc is None or ev.end_date_utc >= cutoff:
                filtered.append(ev)
        return filtered

    async def fetch_event_by_id(self, event_id: str) -> Optional[PolymarketEvent]:
        try:
            raw = await self._get_json(f"/events/{event_id}", params={})
            if isinstance(raw, dict) and raw.get("id"):
                return parse_gamma_event(raw)
        except Exception as exc:
            logger.warning("Gamma fetch_event_by_id(%s) failed: %s", event_id, exc)
        return None
