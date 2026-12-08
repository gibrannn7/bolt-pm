"""Telegram Command and Control (C2) notifier and command handler (strictly zero emojis)."""

from __future__ import annotations

import logging
from typing import Awaitable, Callable, Optional

import httpx

from src.domain.interfaces import INotifier

logger = logging.getLogger(__name__)

CommandCallback = Callable[[str], Awaitable[str]]


class TelegramC2Notifier(INotifier):
    """Plain-text zero-emoji Telegram C2 alerting and command polling client."""

    def __init__(
        self,
        bot_token: str = "",
        chat_id: str = "",
        timeout_sec: float = 10.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._bot_token = bot_token.strip()
        self._chat_id = chat_id.strip()
        self._timeout_sec = timeout_sec
        self._http_client = http_client
        self._last_update_id: int = 0

    @property
    def enabled(self) -> bool:
        return bool(self._bot_token and self._chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self._bot_token}/{method}"

    async def send_alert(self, text: str) -> bool:
        if not self.enabled:
            logger.debug("Telegram C2 disabled; alert suppressed: %s", text.splitlines()[0] if text else "")
            return False

        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout_sec)
        try:
            resp = await client.post(
                self._api_url("sendMessage"),
                json={
                    "chat_id": self._chat_id,
                    "text": text[:4000],
                    "disable_web_page_preview": True,
                },
            )
            resp.raise_for_status()
            return True
        except Exception as exc:
            logger.warning("Telegram sendMessage failed: %s", exc)
            return False
        finally:
            if close_after:
                await client.aclose()

    async def poll_commands_once(
        self,
        handlers: dict[str, CommandCallback],
    ) -> int:
        """Poll getUpdates once and dispatch authorized C2 commands (/status, /positions, /cities, /pause, /resume, /export)."""
        if not self.enabled:
            return 0

        close_after = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout_sec)
        processed = 0
        try:
            resp = await client.get(
                self._api_url("getUpdates"),
                params={"offset": self._last_update_id + 1, "timeout": 1, "limit": 10},
            )
            resp.raise_for_status()
            data = resp.json()
            for update in data.get("result", []):
                update_id = int(update.get("update_id", 0))
                if update_id > self._last_update_id:
                    self._last_update_id = update_id

                msg = update.get("message") or {}
                chat = msg.get("chat") or {}
                if str(chat.get("id", "")) != self._chat_id:
                    continue

                raw_text = str(msg.get("text") or "").strip()
                if not raw_text.startswith("/"):
                    continue

                cmd = raw_text.split()[0].split("@")[0].lower()
                callback = handlers.get(cmd)
                if callback is None:
                    await self.send_alert(
                        "BOLT-PM C2 | Unknown command. Supported: "
                        "/status /positions /cities /pause /resume /export"
                    )
                    continue

                reply = await callback(raw_text)
                if reply:
                    await self.send_alert(reply)
                processed += 1
        except Exception as exc:
            logger.warning("Telegram poll_commands_once failed: %s", exc)
        finally:
            if close_after:
                await client.aclose()
        return processed

    @staticmethod
    def format_order_alert(
        *,
        event_label: str,
        strategy: str,
        station: str,
        bucket: str,
        side: str,
        order_type: str,
        price: str,
        shares: str,
        fair_prob: str,
        net_edge: str,
    ) -> str:
        return (
            f"[BOLT-PM] {event_label}\n"
            f"Strategy: {strategy}\n"
            f"Target: {station} | {bucket}\n"
            f"Action: {side} ({order_type}) @ {price} x {shares} sh\n"
            f"Oracle Fair: {fair_prob} | Net Edge: {net_edge}"
        )

    @staticmethod
    def format_settlement_alert(
        *,
        station: str,
        target_date: str,
        bucket: str,
        side: str,
        settled_temp: str,
        status: str,
        pnl_usd: str,
        equity_usd: str,
    ) -> str:
        return (
            f"[BOLT-PM] POSITION SETTLED\n"
            f"Station: {station} ({target_date}) | Official METAR Max: {settled_temp}\n"
            f"Position: {side} {bucket} -> {status}\n"
            f"Realized PnL: ${pnl_usd} | Equity: ${equity_usd}"
        )
