"""SQLite persistence for deduplicating sales and storing revenue stats."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


@dataclass(frozen=True)
class Sale:
    id_hash: str
    created: str
    buyer_id: int
    buyer_name: str
    item_id: int
    item_name: str
    item_type: str
    net_robux: int
    is_pending: bool
    group_id: str

    @property
    def item_url(self) -> str:
        item_type_lower = (self.item_type or "").lower()
        if self.item_id:
            if item_type_lower == "gamepass":
                return f"https://www.roblox.com/game-pass/{self.item_id}"
            if item_type_lower in ("asset", "purchasableclothing", "shirt", "pants", "tshirt", "ugc"):
                return f"https://www.roblox.com/catalog/{self.item_id}"
        return f"https://www.roblox.com/communities/configure?id={self.group_id}#!/revenue/sales"


@dataclass(frozen=True)
class SalesStats:
    count: int
    total_robux: int


class SalesDatabase:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        if str(db_path) != ":memory:":
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS sales (
                id_hash TEXT PRIMARY KEY,
                group_id TEXT NOT NULL,
                created TEXT NOT NULL,
                buyer_id INTEGER NOT NULL,
                buyer_name TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                item_name TEXT NOT NULL,
                item_type TEXT NOT NULL,
                net_robux INTEGER NOT NULL,
                is_pending INTEGER NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_sales_created ON sales(created DESC);
            CREATE INDEX IF NOT EXISTS idx_sales_group_created ON sales(group_id, created DESC);

            CREATE TABLE IF NOT EXISTS metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def is_seeded(self, group_id: str) -> bool:
        row = self._conn.execute(
            "SELECT value FROM metadata WHERE key = ?",
            (f"seeded:{group_id}",),
        ).fetchone()
        return row is not None and row["value"] == "1"

    def mark_seeded(self, group_id: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, '1')",
            (f"seeded:{group_id}",),
        )
        self._conn.commit()

    def has_sale(self, id_hash: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sales WHERE id_hash = ? LIMIT 1",
            (id_hash,),
        ).fetchone()
        return row is not None

    def record_sale(self, sale: Sale) -> bool:
        """Insert a sale if unseen. Returns True if inserted, False if already present."""
        now_iso = datetime.now(timezone.utc).isoformat()
        cursor = self._conn.execute(
            """
            INSERT OR IGNORE INTO sales (
                id_hash, group_id, created, buyer_id, buyer_name,
                item_id, item_name, item_type, net_robux, is_pending, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sale.id_hash,
                sale.group_id,
                sale.created,
                sale.buyer_id,
                sale.buyer_name,
                sale.item_id,
                sale.item_name,
                sale.item_type,
                sale.net_robux,
                1 if sale.is_pending else 0,
                now_iso,
            ),
        )
        self._conn.commit()
        return cursor.rowcount > 0

    def _range_cutoff_iso(self, period: str) -> str | None:
        now = datetime.now(timezone.utc)
        if period == "today":
            return now.strftime("%Y-%m-%dT00:00:00")
        if period == "7d":
            return (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%S")
        return None

    def get_stats_for_period(self, group_id: str, period: str = "today") -> SalesStats:
        cutoff = self._range_cutoff_iso(period)
        if cutoff is None:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(net_robux), 0) AS total
                FROM sales
                WHERE group_id = ?
                """,
                (group_id,),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(net_robux), 0) AS total
                FROM sales
                WHERE group_id = ? AND created >= ?
                """,
                (group_id, cutoff),
            ).fetchone()
        return SalesStats(count=int(row["cnt"]), total_robux=int(row["total"]))

    def get_today_stats(self, group_id: str) -> SalesStats:
        return self.get_stats_for_period(group_id, "today")

    def get_7d_stats(self, group_id: str) -> SalesStats:
        return self.get_stats_for_period(group_id, "7d")

    def get_all_time_stats(self, group_id: str) -> SalesStats:
        return self.get_stats_for_period(group_id, "all")

    def get_recent_sales(self, group_id: str, limit: int = 10, period: str = "all") -> list[Sale]:
        cutoff = self._range_cutoff_iso(period)
        if cutoff is None:
            rows = self._conn.execute(
                """
                SELECT id_hash, group_id, created, buyer_id, buyer_name,
                       item_id, item_name, item_type, net_robux, is_pending
                FROM sales
                WHERE group_id = ?
                ORDER BY created DESC
                LIMIT ?
                """,
                (group_id, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT id_hash, group_id, created, buyer_id, buyer_name,
                       item_id, item_name, item_type, net_robux, is_pending
                FROM sales
                WHERE group_id = ? AND created >= ?
                ORDER BY created DESC
                LIMIT ?
                """,
                (group_id, cutoff, limit),
            ).fetchall()
        return [
            Sale(
                id_hash=row["id_hash"],
                group_id=row["group_id"],
                created=row["created"],
                buyer_id=int(row["buyer_id"]),
                buyer_name=row["buyer_name"],
                item_id=int(row["item_id"]),
                item_name=row["item_name"],
                item_type=row["item_type"],
                net_robux=int(row["net_robux"]),
                is_pending=bool(row["is_pending"]),
            )
            for row in rows
        ]
