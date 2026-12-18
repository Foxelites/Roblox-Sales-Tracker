"""Automated unit tests for the Roblox Community Sales Tracker."""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from config import Config
from db import Sale, SalesDatabase
from notifier import Notifier
from roblox_client import AuthExpiredError, RateLimitError, RobloxClient
from tracker import run_forever, run_poll_cycle, sync_backlog_silently


def _make_config(db_path: Path, **overrides: object) -> Config:
    defaults: dict[str, object] = dict(
        roblox_group_ids=("123456789",),
        roblox_group_names={},
        roblox_cookie="test-cookie-value",
        poll_interval_seconds=15,
        bark_url="https://api.day.app/testkey123",
        bark_sound="bell",
        bark_group="Sales",
        bark_level="critical",
        bark_volume=5,
        discord_webhook_url="https://discord.com/api/webhooks/123/abc",
        min_robux_alert=0,
        max_alert_age_minutes=2,
        db_path=db_path,
    )
    defaults.update(overrides)
    return Config(**defaults)


def _raw_tx(
    id_hash: str,
    amount: int = 70,
    buyer: str = "PlayerOne",
    item: str = "VIP Pass",
    item_type: str = "GamePass",
    created: str | None = None,
) -> dict:
    return {
        "id": 0,
        "idHash": id_hash,
        "created": created or datetime.now(timezone.utc).isoformat(),
        "isPending": True,
        "agent": {"id": 42, "type": "User", "name": buyer},
        "details": {"id": 999, "name": item, "type": item_type},
        "currency": {"amount": amount, "type": "Robux"},
    }


class TestConfig(unittest.TestCase):
    def test_dotenv_loading_multiple_groups_and_cookie_prefix_strip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "ROBLOX_GROUP_IDS=111111, 222222, 111111, 333333",
                        "ROBLOX_GROUP_NAMES=111111:Alpha Store, 333333:Gamma Goods",
                        'ROBLOX_COOKIE=".ROBLOSECURITY=_|WARNING:-DO-NOT-SHARE|abc"',
                        "BARK_URL=https://api.day.app/mykey/title/body?sound=minuet",
                        "BARK_SOUND=bell",
                        "BARK_VOLUME=5",
                        "POLL_INTERVAL_SECONDS=5",
                    ]
                ),
                encoding="utf-8",
            )
            keys = (
                "ROBLOX_GROUP_ID",
                "ROBLOX_GROUP_IDS",
                "ROBLOX_GROUP_NAME",
                "ROBLOX_GROUP_NAMES",
                "ROBLOX_COOKIE",
                "BARK_URL",
                "BARK_SOUND",
                "BARK_VOLUME",
                "DISCORD_WEBHOOK_URL",
                "POLL_INTERVAL_SECONDS",
            )
            saved = {k: os.environ.pop(k, None) for k in keys}
            try:
                cfg = Config.from_env(env_file)
                self.assertEqual(cfg.roblox_group_ids, ("111111", "222222", "333333"))
                self.assertEqual(cfg.group_name_override("111111"), "Alpha Store")
                self.assertEqual(cfg.group_name_override("222222"), "")
                self.assertEqual(cfg.group_name_override("333333"), "Gamma Goods")
                self.assertEqual(cfg.roblox_cookie, "_|WARNING:-DO-NOT-SHARE|abc")
                self.assertEqual(cfg.bark_url, "https://api.day.app/mykey")
                self.assertEqual(cfg.bark_sound, "bell")
                self.assertEqual(cfg.bark_volume, 5)
                self.assertEqual(cfg.poll_interval_seconds, 10)
                self.assertEqual(cfg.validate_for_polling(), [])
            finally:
                for k in keys:
                    os.environ.pop(k, None)
                    if saved[k] is not None:
                        os.environ[k] = saved[k]

    def test_single_group_legacy_env_vars_still_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_file = Path(tmp) / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "ROBLOX_GROUP_ID=999888",
                        "ROBLOX_GROUP_NAME=Legacy Shop",
                        "ROBLOX_COOKIE=abc",
                        "BARK_URL=https://api.day.app/key",
                    ]
                ),
                encoding="utf-8",
            )
            keys = ("ROBLOX_GROUP_ID", "ROBLOX_GROUP_IDS", "ROBLOX_GROUP_NAME", "ROBLOX_GROUP_NAMES", "ROBLOX_COOKIE", "BARK_URL")
            saved = {k: os.environ.pop(k, None) for k in keys}
            try:
                cfg = Config.from_env(env_file)
                self.assertEqual(cfg.roblox_group_ids, ("999888",))
                self.assertEqual(cfg.group_name_override("999888"), "Legacy Shop")
                self.assertEqual(cfg.validate_for_polling(), [])
            finally:
                for k in keys:
                    os.environ.pop(k, None)
                    if saved[k] is not None:
                        os.environ[k] = saved[k]

    def test_validation_rejects_missing_or_non_numeric_group_ids_and_bad_urls(self) -> None:
        cfg_empty = _make_config(
            Path(":memory:"),
            roblox_group_ids=(),
            bark_url="not-a-url",
            discord_webhook_url="ftp://invalid",
        )
        self.assertEqual(len(cfg_empty.validate_for_polling()), 3)

        cfg_bad_id = _make_config(Path(":memory:"), roblox_group_ids=("12345", "notanumber"))
        self.assertEqual(len(cfg_bad_id.validate_group_ids()), 1)


class TestDatabaseAndPollCycle(unittest.TestCase):
    def test_first_run_seeds_silently_then_notifies_new_sales_in_order(self) -> None:
        db = SalesDatabase(Path(":memory:"))
        cfg = _make_config(Path(":memory:"), min_robux_alert=10)
        client = RobloxClient(cfg.roblox_group_ids[0], cfg.roblox_cookie)
        notifier = MagicMock(spec=Notifier)

        initial_payload = {
            "nextPageCursor": None,
            "data": [_raw_tx("hash-2", amount=100), _raw_tx("hash-1", amount=50)],
        }
        with patch.object(client, "_get_json", return_value=initial_payload):
            notified = run_poll_cycle(cfg, db, client, notifier)

        self.assertEqual(notified, 0)
        self.assertTrue(db.is_seeded(cfg.roblox_group_ids[0]))
        notifier.notify_sale.assert_not_called()

        next_payload = {
            "nextPageCursor": None,
            "data": [
                _raw_tx("hash-5", amount=200, buyer="Alice", item="Sword"),
                _raw_tx("hash-4", amount=5, buyer="TinyBuyer", item="CheapShirt"),
                _raw_tx("hash-3", amount=70, buyer="Bob", item="VIP"),
                _raw_tx("hash-2", amount=100),
            ],
        }
        with patch.object(client, "_get_json", return_value=next_payload), patch.object(
            client, "fetch_group_name", return_value="My Store"
        ), patch.object(
            client, "fetch_item_thumbnail", return_value="https://tr.rbxcdn.com/thumb.png"
        ):
            notified = run_poll_cycle(cfg, db, client, notifier)

        self.assertEqual(notified, 2)
        self.assertEqual(notifier.notify_sale.call_args_list[0].args[0].id_hash, "hash-3")
        self.assertEqual(notifier.notify_sale.call_args_list[0].kwargs["group_name"], "My Store")
        self.assertEqual(notifier.notify_sale.call_args_list[1].args[0].id_hash, "hash-5")
        db.close()

    def test_skips_thumbnail_lookup_when_discord_disabled(self) -> None:
        db = SalesDatabase(Path(":memory:"))
        cfg = _make_config(Path(":memory:"), discord_webhook_url="")
        client = RobloxClient(cfg.roblox_group_ids[0], cfg.roblox_cookie)
        notifier = MagicMock(spec=Notifier)

        db.mark_seeded(cfg.roblox_group_ids[0])
        payload = {"nextPageCursor": None, "data": [_raw_tx("h1", amount=50)]}
        with patch.object(client, "_get_json", return_value=payload), patch.object(
            client, "fetch_group_name", return_value="My Store"
        ), patch.object(
            client, "fetch_item_thumbnail"
        ) as thumb_mock:
            notified = run_poll_cycle(cfg, db, client, notifier)

        self.assertEqual(notified, 1)
        thumb_mock.assert_not_called()
        db.close()

    def test_sync_backlog_silently_records_without_notifying_and_skips_stale_sales(self) -> None:
        db = SalesDatabase(Path(":memory:"))
        cfg = _make_config(Path(":memory:"), max_alert_age_minutes=2)
        client = RobloxClient(cfg.roblox_group_ids[0], cfg.roblox_cookie)
        notifier = MagicMock(spec=Notifier)

        db.record_sale(client._parse_sale(_raw_tx("h1", amount=10)))
        db.mark_seeded(cfg.roblox_group_ids[0])

        backlog_payload = {
            "nextPageCursor": None,
            "data": [_raw_tx("h3", amount=30), _raw_tx("h2", amount=20), _raw_tx("h1", amount=10)],
        }
        with patch.object(client, "_get_json", return_value=backlog_payload):
            skipped = sync_backlog_silently(cfg, db, client)
        self.assertEqual(skipped, 2)

        live_payload = {
            "nextPageCursor": None,
            "data": [
                _raw_tx("h5", amount=50, buyer="Fresh"),
                _raw_tx("h4", amount=40, buyer="Old", created="2020-01-01T00:00:00Z"),
                _raw_tx("h3", amount=30),
            ],
        }
        with patch.object(client, "_get_json", return_value=live_payload), patch.object(
            client, "fetch_group_name", return_value="My Store"
        ), patch.object(
            client, "fetch_item_thumbnail", return_value=None
        ):
            notified = run_poll_cycle(cfg, db, client, notifier)

        self.assertEqual(notified, 1)
        self.assertEqual(notifier.notify_sale.call_args.args[0].id_hash, "h5")
        db.close()

    def test_multi_group_polling_isolates_auth_error_on_one_group(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "sales.db"
            cfg = _make_config(
                db_path,
                roblox_group_ids=("111", "222"),
                roblox_group_names={"222": "Second Group"},
                discord_webhook_url="",
            )

            db = SalesDatabase(db_path)
            db.mark_seeded("111")
            db.mark_seeded("222")
            db.close()

            def fake_get_json(self_client: RobloxClient, url: str, authenticated: bool = True) -> dict:
                if self_client.group_id == "111":
                    raise AuthExpiredError("403 on group 111")
                return {"nextPageCursor": None, "data": [_raw_tx("g2-sale", amount=80, item="Cool Hat")]}

            with patch.object(RobloxClient, "_get_json", fake_get_json), patch.object(
                Notifier, "notify_sale"
            ) as sale_mock, patch.object(Notifier, "notify_system") as sys_mock:
                exit_code = run_forever(cfg, once=True)

            self.assertEqual(exit_code, 1)
            sys_mock.assert_called_once()
            self.assertEqual(sys_mock.call_args.kwargs["group_id"], "111")
            sale_mock.assert_called_once()
            self.assertEqual(sale_mock.call_args.args[0].group_id, "222")
            self.assertEqual(sale_mock.call_args.kwargs["group_name"], "Second Group")

    def test_period_stats_today_7d_and_all_time(self) -> None:
        db = SalesDatabase(Path(":memory:"))
        now = datetime.now(timezone.utc)
        three_days_ago = (now - timedelta(days=3)).isoformat()
        thirty_days_ago = (now - timedelta(days=30)).isoformat()

        db.record_sale(Sale("s1", now.isoformat(), 1, "A", 10, "Item1", "Asset", 100, True, "123456789"))
        db.record_sale(Sale("s2", three_days_ago, 2, "B", 11, "Item2", "Asset", 200, False, "123456789"))
        db.record_sale(Sale("s3", thirty_days_ago, 3, "C", 12, "Item3", "Asset", 300, False, "123456789"))

        self.assertEqual(db.get_today_stats("123456789").total_robux, 100)
        self.assertEqual(db.get_7d_stats("123456789").total_robux, 300)
        self.assertEqual(db.get_all_time_stats("123456789").total_robux, 600)
        db.close()


class TestNotifier(unittest.TestCase):
    def test_bark_and_discord_payloads(self) -> None:
        cfg = _make_config(Path(":memory:"))
        notifier = Notifier(cfg)
        sale = Sale(
            id_hash="h99",
            created="2026-12-17T12:00:00Z",
            buyer_id=777,
            buyer_name="CoolBuyer",
            item_id=555,
            item_name="Golden Cape",
            item_type="Asset",
            net_robux=140,
            is_pending=True,
            group_id="123456789",
        )

        posted: list[tuple[str, dict]] = []

        def fake_post(url: str, payload: dict) -> None:
            posted.append((url, payload))

        with patch.object(notifier, "_post_json", side_effect=fake_post):
            notifier.notify_sale(sale, group_name="Pixel Apparel", thumbnail_url="https://tr.rbxcdn.com/cape.png")

        self.assertEqual(len(posted), 2)

        bark_url, bark_body = posted[0]
        self.assertEqual(bark_url, "https://api.day.app/testkey123")
        self.assertEqual(bark_body["title"], "Roblox")
        self.assertEqual(bark_body["body"], "Pixel Apparel has a new order: Golden Cape")
        self.assertEqual(bark_body["sound"], "bell")
        self.assertEqual(bark_body["level"], "critical")
        self.assertEqual(bark_body["volume"], 5)

        disc_url, disc_body = posted[1]
        self.assertEqual(disc_url, cfg.discord_webhook_url)
        embed = disc_body["embeds"][0]
        self.assertEqual(embed["title"], "Roblox")
        self.assertEqual(embed["description"], "Pixel Apparel has a new order: Golden Cape")
        self.assertEqual(embed["url"], "https://www.roblox.com/catalog/555")
        self.assertEqual(embed["thumbnail"]["url"], "https://tr.rbxcdn.com/cape.png")


class TestErrorClassification(unittest.TestCase):
    def test_http_401_raises_auth_expired(self) -> None:
        client = RobloxClient("123456789", "bad-cookie")
        err = urllib.error.HTTPError(
            url="https://economy.roblox.com/v2/groups/123456789/transactions",
            code=401,
            msg="Unauthorized",
            hdrs={},
            fp=io.BytesIO(b'{"errors":[{"message":"Unauthorized"}]}'),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(AuthExpiredError):
                client.fetch_sales_page()

    def test_http_429_raises_rate_limit_with_retry_after(self) -> None:
        client = RobloxClient("123456789", "cookie")
        err = urllib.error.HTTPError(
            url="https://economy.roblox.com/v2/groups/123456789/transactions",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "90"},
            fp=io.BytesIO(b"rate limited"),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(RateLimitError) as ctx:
                client.fetch_sales_page()
        self.assertEqual(ctx.exception.retry_after, 90)

    def test_fetch_group_name_caches_result(self) -> None:
        client = RobloxClient("123456789", "cookie")
        with patch.object(client, "_get_json", return_value={"id": 123456789, "name": "Pixel Apparel"}) as mock_get:
            self.assertEqual(client.fetch_group_name(), "Pixel Apparel")
            self.assertEqual(client.fetch_group_name(), "Pixel Apparel")
        mock_get.assert_called_once()


if __name__ == "__main__":
    unittest.main()
