"""Notification delivery for Bark (iPhone push) and Discord webhooks."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

from config import Config
from db import Sale

logger = logging.getLogger(__name__)

USER_AGENT = "RobloxSalesTracker/1.0"


class Notifier:
    def __init__(self, config: Config, timeout: int = 15) -> None:
        self.config = config
        self.timeout = timeout

    def _post_json(self, url: str, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": USER_AGENT,
        }
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            raise RuntimeError(f"HTTP {exc.code} from {url}: {body}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Network error posting to {url}: {exc.reason}") from exc

    def _send_bark(
        self,
        title: str,
        body: str,
        url: str | None = None,
        level: str | None = None,
        sound: str | None = None,
        volume: int | None = None,
    ) -> bool:
        if not self.config.bark_url:
            return False

        chosen_level = level or self.config.bark_level or "timeSensitive"
        chosen_volume = volume if volume is not None else self.config.bark_volume
        if chosen_volume is not None and chosen_level != "critical":
            chosen_level = "critical"

        payload: dict = {
            "title": title,
            "body": body,
            "group": self.config.bark_group,
            "level": chosen_level,
        }
        if url:
            payload["url"] = url
        chosen_sound = sound if sound is not None else self.config.bark_sound
        if chosen_sound:
            payload["sound"] = chosen_sound
        if chosen_volume is not None:
            payload["volume"] = chosen_volume

        self._post_json(self.config.bark_url, payload)
        return True

    def _send_discord(self, embed: dict) -> bool:
        if not self.config.discord_webhook_url:
            return False

        payload = {
            "username": "Roblox Sales",
            "embeds": [embed],
        }
        self._post_json(self.config.discord_webhook_url, payload)
        return True

    def notify_sale(
        self,
        sale: Sale,
        group_name: str | None = None,
        thumbnail_url: str | None = None,
    ) -> None:
        resolved_group = (
            group_name
            or self.config.group_name_override(sale.group_id)
            or f"Group {sale.group_id}"
        ).strip()
        title = "Roblox"
        message = f"{resolved_group} has a new order: {sale.item_name}"
        errors: list[str] = []

        if self.config.bark_url:
            try:
                self._send_bark(
                    title=title,
                    body=message,
                    url=sale.item_url,
                )
            except Exception as exc:
                errors.append(f"bark: {exc}")

        if self.config.discord_webhook_url:
            embed: dict = {
                "title": title,
                "url": sale.item_url,
                "description": message,
                "color": 0x18181B,
            }
            if sale.created:
                embed["timestamp"] = sale.created
            if thumbnail_url:
                embed["thumbnail"] = {"url": thumbnail_url}

            try:
                self._send_discord(embed)
            except Exception as exc:
                errors.append(f"discord: {exc}")

        if errors:
            raise RuntimeError("; ".join(errors))

    def notify_system(
        self,
        title: str,
        message: str,
        urgent: bool = False,
        group_id: str | None = None,
    ) -> None:
        target_group = group_id or (self.config.roblox_group_ids[0] if self.config.roblox_group_ids else "")
        if self.config.bark_url:
            try:
                self._send_bark(
                    title=title,
                    body=message,
                    url=self.config.sales_page_url(target_group) if target_group else None,
                    level="critical" if urgent else "active",
                )
            except Exception as exc:
                logger.error("Failed to send Bark system notification: %s", exc)

        if self.config.discord_webhook_url:
            embed: dict = {
                "title": title,
                "description": message,
                "color": 0xEF4444 if urgent else 0x3B82F6,
            }
            if target_group:
                embed["footer"] = {"text": f"Community {target_group}"}
            try:
                self._send_discord(embed)
            except Exception as exc:
                logger.error("Failed to send Discord system notification: %s", exc)
