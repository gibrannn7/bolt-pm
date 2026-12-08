"""Polymarket geoblock compliance guard (fail-closed in LIVE mode)."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Optional

import httpx

from src.domain.dtos import GeoblockStatusDTO
from src.domain.enums import GeoblockState
from src.domain.interfaces import IGeoblockClient

logger = logging.getLogger(__name__)


class PolymarketGeoblockClient(IGeoblockClient):
    """Checks GET https://polymarket.com/api/geoblock with fail-closed semantics."""

    def __init__(
        self,
        url: str = "https://polymarket.com/api/geoblock",
        timeout_sec: float = 10.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._url = url
        self._timeout_sec = timeout_sec
        self._http_client = http_client

    async def check(self) -> GeoblockStatusDTO:
        now = datetime.now(timezone.utc)
        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(
            timeout=self._timeout_sec,
            headers={"User-Agent": "BOLT-PM/1.0"},
        )
        try:
            resp = await client.get(self._url)
            resp.raise_for_status()
            data = resp.json()
            blocked = bool(data.get("blocked", True))
            country = str(data.get("country", "") or "")
            region = str(data.get("region", "") or "")
            ip = str(data.get("ip", "") or "")
            state = GeoblockState.BLOCKED if blocked else GeoblockState.CLEAR
            status = GeoblockStatusDTO(
                state=state,
                blocked=blocked,
                country=country,
                region=region,
                ip=ip,
                checked_at=now,
            )
            logger.info(
                "Geoblock check complete: state=%s blocked=%s country=%s region=%s",
                status.state.value,
                status.blocked,
                status.country or "N/A",
                status.region or "N/A",
            )
            return status
        except Exception as exc:
            err_detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            logger.warning("Geoblock check failed (fail-closed): %s", err_detail)
            return GeoblockStatusDTO(
                state=GeoblockState.UNREACHABLE,
                blocked=True,
                checked_at=now,
                error=err_detail,
            )
        finally:
            if close_after:
                await client.aclose()
