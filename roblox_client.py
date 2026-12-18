"""Roblox Economy API client for polling community sales transactions."""

from __future__ import annotations

import hashlib
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from db import Sale

logger = logging.getLogger(__name__)

USER_AGENT = "RobloxSalesTracker/1.0"


class RobloxAPIError(Exception):
    """Base error for Roblox API failures."""


class AuthExpiredError(RobloxAPIError):
    """Raised when the .ROBLOSECURITY cookie is expired, invalid, or lacks permissions."""


class RateLimitError(RobloxAPIError):
    """Raised when Roblox returns HTTP 429 Too Many Requests."""

    def __init__(self, message: str, retry_after: int = 60) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class RobloxClient:
    def __init__(self, group_id: str, cookie: str, timeout: int = 15) -> None:
        self.group_id = group_id
        self.cookie = cookie
        self.timeout = timeout
        self._group_name: str | None = None
        self._thumbnail_cache: dict[tuple[str, int], str | None] = {}

    def _get_json(self, url: str, authenticated: bool = True) -> dict:
        headers = {
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if authenticated:
            headers["Cookie"] = f".ROBLOSECURITY={self.cookie}"

        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
                return json.loads(body)
        except urllib.error.HTTPError as exc:
            error_body = ""
            try:
                error_body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass

            if exc.code in (401, 403):
                raise AuthExpiredError(
                    f"Roblox returned HTTP {exc.code}. Cookie may be expired or alt lacks 'View group funds' permission. {error_body}"
                ) from exc
            if exc.code == 429:
                retry_after_raw = exc.headers.get("Retry-After", "60") if exc.headers else "60"
                try:
                    retry_after = max(15, int(retry_after_raw))
                except ValueError:
                    retry_after = 60
                raise RateLimitError(
                    f"Roblox rate-limited requests (HTTP 429). Retry after {retry_after}s.",
                    retry_after=retry_after,
                ) from exc
            raise RobloxAPIError(f"Roblox HTTP {exc.code}: {error_body}") from exc
        except urllib.error.URLError as exc:
            raise RobloxAPIError(f"Network error contacting Roblox: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise RobloxAPIError(f"Invalid JSON from Roblox API: {exc}") from exc

    def _parse_sale(self, raw: dict) -> Sale:
        agent = raw.get("agent") or {}
        details = raw.get("details") or {}
        currency = raw.get("currency") or {}

        created = str(raw.get("created") or "")
        buyer_id = int(agent.get("id") or 0)
        buyer_name = str(agent.get("name") or "Unknown Buyer")
        item_id = int(details.get("id") or 0)
        item_name = str(details.get("name") or "Unknown Item")
        item_type = str(details.get("type") or "Item")
        net_robux = int(currency.get("amount") or 0)
        is_pending = bool(raw.get("isPending", False))

        id_hash = str(raw.get("idHash") or "").strip()
        if not id_hash:
            # Fallback deterministic key if Roblox omits idHash
            raw_id = raw.get("id")
            fallback_seed = f"{self.group_id}|{raw_id}|{created}|{buyer_id}|{item_id}|{net_robux}"
            id_hash = hashlib.sha256(fallback_seed.encode("utf-8")).hexdigest()

        return Sale(
            id_hash=id_hash,
            created=created,
            buyer_id=buyer_id,
            buyer_name=buyer_name,
            item_id=item_id,
            item_name=item_name,
            item_type=item_type,
            net_robux=net_robux,
            is_pending=is_pending,
            group_id=self.group_id,
        )

    def fetch_sales_page(self, limit: int = 25, cursor: str | None = None) -> tuple[list[Sale], str | None]:
        params: dict[str, str | int] = {
            "limit": limit,
            "sortOrder": "Desc",
            "transactionType": "Sale",
        }
        if cursor:
            params["cursor"] = cursor

        query = urllib.parse.urlencode(params)
        url = f"https://economy.roblox.com/v2/groups/{self.group_id}/transactions?{query}"
        payload = self._get_json(url, authenticated=True)

        sales = [self._parse_sale(item) for item in payload.get("data", [])]
        next_cursor = payload.get("nextPageCursor") or None
        return sales, next_cursor

    def fetch_new_sales(
        self,
        is_known: Callable[[str], bool],
        max_pages: int = 5,
    ) -> list[Sale]:
        """Fetch unseen sales across up to max_pages, returned oldest-first."""
        unseen: list[Sale] = []
        cursor: str | None = None

        for _ in range(max_pages):
            page_sales, next_cursor = self.fetch_sales_page(limit=25, cursor=cursor)
            if not page_sales:
                break

            hit_known = False
            for sale in page_sales:
                if is_known(sale.id_hash):
                    hit_known = True
                    break
                unseen.append(sale)

            if hit_known or not next_cursor:
                break
            cursor = next_cursor

        unseen.reverse()
        return unseen

    def fetch_group_name(self) -> str | None:
        """Best-effort cached lookup for the Roblox community/group name."""
        if self._group_name:
            return self._group_name
        if not self.group_id or not self.group_id.isdigit():
            return None

        url = f"https://groups.roblox.com/v1/groups/{self.group_id}"
        try:
            payload = self._get_json(url, authenticated=False)
            name = str(payload.get("name") or "").strip()
            if name:
                self._group_name = name
                return name
        except Exception as exc:
            logger.debug("Group name lookup skipped for %s: %s", self.group_id, exc)
        return None

    def fetch_item_thumbnail(self, sale: Sale) -> str | None:
        """Best-effort cached lookup for an item/gamepass thumbnail URL."""
        if not sale.item_id:
            return None

        item_type = (sale.item_type or "").lower()
        cache_key = (item_type, sale.item_id)
        if cache_key in self._thumbnail_cache:
            return self._thumbnail_cache[cache_key]

        if item_type == "gamepass":
            url = (
                f"https://thumbnails.roblox.com/v1/game-passes"
                f"?gamePassIds={sale.item_id}&size=150x150&format=Png&isCircular=false"
            )
        else:
            url = (
                f"https://thumbnails.roblox.com/v1/assets"
                f"?assetIds={sale.item_id}&size=150x150&format=Png&isCircular=false"
            )

        image_url: str | None = None
        try:
            payload = self._get_json(url, authenticated=False)
            data = payload.get("data") or []
            if data and data[0].get("state") == "Completed":
                image_url = data[0].get("imageUrl") or None
        except Exception as exc:
            logger.debug("Thumbnail lookup skipped for %s %s: %s", item_type, sale.item_id, exc)

        if len(self._thumbnail_cache) > 500:
            self._thumbnail_cache.clear()
        self._thumbnail_cache[cache_key] = image_url
        return image_url
