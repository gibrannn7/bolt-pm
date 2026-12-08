"""Polymarket CLOB public reader and Dual-Version (V1 + Protocol V2) LIVE adapter."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import logging
from typing import Any, Optional

import httpx

from src.domain.dtos import OrderBookDTO, OrderBookLevelDTO, PriceHistoryPointDTO
from src.domain.entities import ZERO
from src.domain.enums import ExecutionMode, GeoblockState, OrderType, ProtocolVersion
from src.domain.interfaces import IClobClient, IGeoblockClient

logger = logging.getLogger(__name__)

MAX_PRICE_HISTORY_WINDOW_SEC = 30 * 86400  # Strict bounded window guard (never interval=max)


class GeoblockBlockedError(RuntimeError):
    """Raised in LIVE mode when polymarket.com/api/geoblock blocks or fails."""


def _to_dec(raw: Any, default: Decimal = ZERO) -> Decimal:
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError, TypeError):
        return default


def parse_orderbook_payload(asset_id: str, payload: dict[str, Any]) -> OrderBookDTO:
    """Parse raw CLOB /book JSON payload into sorted Decimal OrderBookDTO."""
    raw_bids = payload.get("bids") or []
    raw_asks = payload.get("asks") or []

    bids = sorted(
        (
            OrderBookLevelDTO(price=_to_dec(b.get("price")), size=_to_dec(b.get("size")))
            for b in raw_bids
            if isinstance(b, dict) and _to_dec(b.get("size")) > ZERO and _to_dec(b.get("price")) > ZERO
        ),
        key=lambda lvl: lvl.price,
        reverse=True,
    )
    asks = sorted(
        (
            OrderBookLevelDTO(price=_to_dec(a.get("price")), size=_to_dec(a.get("size")))
            for a in raw_asks
            if isinstance(a, dict) and _to_dec(a.get("size")) > ZERO and _to_dec(a.get("price")) > ZERO
        ),
        key=lambda lvl: lvl.price,
    )

    tick_size = _to_dec(payload.get("tick_size"), Decimal("0.01"))
    if tick_size <= ZERO:
        tick_size = Decimal("0.01")

    min_order_size = _to_dec(payload.get("min_order_size"), Decimal("5"))
    if min_order_size <= ZERO:
        min_order_size = Decimal("5")

    ts_raw = payload.get("timestamp")
    ts_utc = datetime.now(timezone.utc)
    if ts_raw:
        try:
            ts_int = int(ts_raw)
            if ts_int > 10**12:
                ts_int = ts_int // 1000
            ts_utc = datetime.fromtimestamp(ts_int, tz=timezone.utc)
        except (ValueError, TypeError):
            pass

    last_trade_raw = payload.get("last_trade_price")
    last_trade = _to_dec(last_trade_raw) if last_trade_raw not in (None, "") else None

    return OrderBookDTO(
        asset_id=asset_id,
        bids=tuple(bids),
        asks=tuple(asks),
        tick_size=tick_size,
        min_order_size=min_order_size,
        timestamp_utc=ts_utc,
        last_trade_price=last_trade,
    )


def build_live_order_payload(
    *,
    asset_id: str,
    protocol_version: ProtocolVersion,
    price: Decimal,
    shares: Decimal,
    order_type: OrderType,
    tick_size: Decimal,
) -> dict[str, Any]:
    """Construct mutually-exclusive Protocol V2 (position_id / ExchangeV3) or V1 (token_id) order args.

    Protocol V2 (Dec 1, 2026+) uses position_id -> ExchangeV3 EIP-712 domain v3 / pUSD.
    Legacy V1 uses token_id -> CTFExchange / USDC.
    Never supplies both token_id and position_id in the same order payload.
    """
    if not asset_id:
        raise ValueError("asset_id must be non-empty")
    if price <= ZERO or price >= Decimal("1"):
        raise ValueError(f"price must lie strictly in (0, 1); got {price}")
    if shares <= ZERO:
        raise ValueError(f"shares must be positive; got {shares}")

    order_args: dict[str, Any] = {
        "price": float(price),
        "size": float(shares),
        "side": "BUY",
    }
    if protocol_version == ProtocolVersion.V2:
        order_args["position_id"] = asset_id
    else:
        order_args["token_id"] = asset_id

    return {
        "protocol_version": protocol_version.value,
        "exchange": "ExchangeV3" if protocol_version == ProtocolVersion.V2 else "CTFExchange",
        "collateral": "pUSD" if protocol_version == ProtocolVersion.V2 else "USDC",
        "eip712_domain_version": "3" if protocol_version == ProtocolVersion.V2 else "1",
        "order_args": order_args,
        "options": {"tick_size": str(tick_size)},
        "order_type": order_type.value,
    }


class PolymarketClobClient(IClobClient):
    """CLOB reader (httpx) + LIVE polymarket-client>=0.12.0 dual V1/V2 execution adapter."""

    def __init__(
        self,
        base_url: str = "https://clob.polymarket.com",
        mode: ExecutionMode = ExecutionMode.PAPER,
        chain_id: int = 137,
        private_key: str = "",
        funder_address: str = "",
        signature_type: int = 0,
        geoblock_client: Optional[IGeoblockClient] = None,
        timeout_sec: float = 15.0,
        http_client: Optional[httpx.AsyncClient] = None,
        sdk_client: Optional[Any] = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._mode = mode
        self._chain_id = chain_id
        self._private_key = private_key
        self._funder_address = funder_address
        self._signature_type = signature_type
        self._geoblock_client = geoblock_client
        self._timeout_sec = timeout_sec
        self._http_client = http_client
        self._sdk_client = sdk_client

    async def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._timeout_sec,
            headers={"User-Agent": "BOLT-PM/1.0"},
        )
        try:
            resp = await client.get(f"{self._base_url}{path}", params=params)
            resp.raise_for_status()
            return resp.json()
        finally:
            if close_after:
                await client.aclose()

    async def get_orderbook(self, asset_id: str) -> Optional[OrderBookDTO]:
        try:
            data = await self._get_json("/book", params={"token_id": asset_id})
            if not isinstance(data, dict):
                return None
            return parse_orderbook_payload(asset_id, data)
        except Exception as exc:
            logger.debug("CLOB /book fetch failed for %s: %s", asset_id[:16], exc)
            return None

    async def get_midpoint(self, asset_id: str) -> Optional[Decimal]:
        try:
            data = await self._get_json("/midpoint", params={"token_id": asset_id})
            if isinstance(data, dict) and data.get("mid") is not None:
                return _to_dec(data["mid"])
        except Exception as exc:
            logger.debug("CLOB /midpoint fetch failed for %s: %s", asset_id[:16], exc)
        return None

    async def get_prices_history(
        self,
        asset_id: str,
        start_ts: int,
        end_ts: int,
        fidelity: int = 60,
    ) -> list[PriceHistoryPointDTO]:
        """Fetch historical prices strictly using bounded startTs & endTs (never interval=max)."""
        if start_ts <= 0 or end_ts <= start_ts:
            raise ValueError(f"Invalid bounded timestamps: start_ts={start_ts}, end_ts={end_ts}")
        if (end_ts - start_ts) > MAX_PRICE_HISTORY_WINDOW_SEC:
            raise ValueError(
                f"Bounded window {(end_ts - start_ts)}s exceeds max {MAX_PRICE_HISTORY_WINDOW_SEC}s"
            )
        params = {
            "market": asset_id,
            "startTs": int(start_ts),
            "endTs": int(end_ts),
            "fidelity": int(fidelity),
        }
        data = await self._get_json("/prices-history", params=params)
        history = data.get("history", []) if isinstance(data, dict) else []
        points: list[PriceHistoryPointDTO] = []
        for item in history:
            if not isinstance(item, dict):
                continue
            t_raw = item.get("t")
            p_raw = item.get("p")
            if t_raw is None or p_raw is None:
                continue
            points.append(
                PriceHistoryPointDTO(
                    timestamp_utc=datetime.fromtimestamp(int(t_raw), tz=timezone.utc),
                    price=_to_dec(p_raw),
                )
            )
        return points

    async def get_fee_rate_bps(self, asset_id: str) -> Optional[int]:
        try:
            data = await self._get_json("/fee-rate", params={"token_id": asset_id})
            if isinstance(data, dict):
                raw = data.get("base_fee") if data.get("base_fee") is not None else data.get("fee_rate_bps")
                if raw is not None:
                    return int(float(raw))
        except Exception:
            return None
        return None

    def _ensure_live_sdk_client(self) -> Any:
        """Lazily initialize unified polymarket-client>=0.12.0 for LIVE execution."""
        if self._sdk_client is not None:
            return self._sdk_client
        if not self._private_key:
            raise RuntimeError("POLYMARKET_PRIVATE_KEY is required in EXECUTION_MODE=LIVE")

        # Try unified polymarket-client>=0.12.0 first (Protocol V2 ExchangeV3 + V1)
        try:
            from polymarket import Client  # type: ignore[import-not-found]

            client = Client(
                host=self._base_url,
                key=self._private_key,
                chain_id=self._chain_id,
                funder=self._funder_address or None,
                signature_type=self._signature_type,
            )
            if hasattr(client, "create_or_derive_api_creds") and hasattr(client, "set_api_creds"):
                creds = client.create_or_derive_api_creds()
                client.set_api_creds(creds)
            self._sdk_client = client
            return client
        except ImportError:
            pass

        # Fallback to py_clob_client_v2 if installed instead of polymarket-client
        try:
            from py_clob_client_v2 import ClobClient  # type: ignore[import-not-found]

            client = ClobClient(
                host=self._base_url,
                chain_id=self._chain_id,
                key=self._private_key,
                funder=self._funder_address or None,
                signature_type=self._signature_type,
            )
            creds = client.create_or_derive_api_key()
            client.set_api_creds(creds)
            self._sdk_client = client
            return client
        except ImportError as exc:
            raise RuntimeError(
                "LIVE mode requires 'polymarket-client>=0.12.0' (pip install polymarket-client>=0.12.0)"
            ) from exc

    async def assert_geoblock_clear_for_live(self) -> None:
        """Fail-closed geoblock check required on startup and pre-order in LIVE mode."""
        if self._mode != ExecutionMode.LIVE:
            return
        if self._geoblock_client is None:
            raise GeoblockBlockedError("Geoblock client is missing; refusing LIVE order (fail-closed)")
        status = await self._geoblock_client.check()
        if status.blocked or status.state != GeoblockState.CLEAR:
            raise GeoblockBlockedError(
                f"Geoblock refused LIVE execution: state={status.state.value} "
                f"country={status.country} error={status.error}"
            )

    async def post_live_order(
        self,
        *,
        asset_id: str,
        protocol_version: ProtocolVersion,
        price: Decimal,
        shares: Decimal,
        order_type: OrderType,
        tick_size: Decimal,
    ) -> dict[str, Any]:
        """Post a live order through Protocol V2 (position_id) or V1 (token_id)."""
        if self._mode != ExecutionMode.LIVE:
            raise RuntimeError("post_live_order cannot be called when EXECUTION_MODE != LIVE")

        await self.assert_geoblock_clear_for_live()
        payload = build_live_order_payload(
            asset_id=asset_id,
            protocol_version=protocol_version,
            price=price,
            shares=shares,
            order_type=order_type,
            tick_size=tick_size,
        )
        sdk = self._ensure_live_sdk_client()

        def _submit() -> dict[str, Any]:
            resp = sdk.create_and_post_order(
                order_args=payload["order_args"],
                options=payload["options"],
                order_type=payload["order_type"],
            )
            return resp if isinstance(resp, dict) else {"raw_response": resp}

        return await asyncio.to_thread(_submit)

    async def cancel_live_order(self, external_order_id: str) -> bool:
        if self._mode != ExecutionMode.LIVE:
            return True
        sdk = self._ensure_live_sdk_client()

        def _cancel() -> bool:
            resp = sdk.cancel(external_order_id)
            return bool(resp)

        try:
            return await asyncio.to_thread(_cancel)
        except Exception as exc:
            logger.warning("Failed to cancel live order %s: %s", external_order_id, exc)
            return False
