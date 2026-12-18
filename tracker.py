#!/usr/bin/env python3
"""Roblox Community Sales Tracker -> Bark (iPhone) & Discord."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from config import Config
from db import Sale, SalesDatabase
from notifier import Notifier
from roblox_client import AuthExpiredError, RateLimitError, RobloxAPIError, RobloxClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("tracker")

AUTH_ALERT_COOLDOWN_SECONDS = 6 * 3600


def _is_sale_too_old(sale: Sale, max_age_minutes: int) -> bool:
    """Return True if sale timestamp is older than max_age_minutes (0 = no limit)."""
    if max_age_minutes <= 0 or not sale.created:
        return False
    try:
        created_dt = datetime.fromisoformat(sale.created.replace("Z", "+00:00"))
        if created_dt.tzinfo is None:
            created_dt = created_dt.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - created_dt).total_seconds()
        return age_seconds > max_age_minutes * 60
    except ValueError:
        return False


def sync_backlog_silently(config: Config, db: SalesDatabase, client: RobloxClient) -> int:
    """Silently record all current unseen sales for client.group_id without sending notifications."""
    group_id = client.group_id
    if not db.is_seeded(group_id):
        sales, _ = client.fetch_sales_page(limit=25)
    else:
        sales = client.fetch_new_sales(is_known=db.has_sale, max_pages=10)

    inserted = 0
    for sale in sales:
        if db.record_sale(sale):
            inserted += 1
    db.mark_seeded(group_id)
    return inserted


def run_poll_cycle(
    config: Config,
    db: SalesDatabase,
    client: RobloxClient,
    notifier: Notifier,
) -> int:
    """Run one poll cycle for client.group_id. Returns the number of newly notified sales."""
    group_id = client.group_id
    if not db.is_seeded(group_id):
        logger.info("First run for community %s — indexing existing sales silently...", group_id)
        initial_sales, _ = client.fetch_sales_page(limit=25)
        for sale in initial_sales:
            db.record_sale(sale)
        db.mark_seeded(group_id)
        logger.info(
            "Seeded %d existing sale(s) for community %s. Future sales will trigger notifications immediately.",
            len(initial_sales),
            group_id,
        )
        return 0

    new_sales = client.fetch_new_sales(is_known=db.has_sale, max_pages=5)
    if not new_sales:
        return 0

    notified_count = 0
    for sale in new_sales:
        if not db.record_sale(sale):
            continue

        if _is_sale_too_old(sale, config.max_alert_age_minutes):
            logger.info(
                "[%s] Recorded backlog sale silently (older than %dm): +R$ %d | %s",
                group_id,
                config.max_alert_age_minutes,
                sale.net_robux,
                sale.item_name,
            )
            continue

        if sale.net_robux < config.min_robux_alert:
            logger.info(
                "[%s] Recorded sale below MIN_ROBUX_ALERT (%d < %d): %s",
                group_id,
                sale.net_robux,
                config.min_robux_alert,
                sale.item_name,
            )
            continue

        group_name = config.group_name_override(group_id) or client.fetch_group_name()
        thumbnail_url = client.fetch_item_thumbnail(sale) if config.discord_webhook_url else None
        try:
            notifier.notify_sale(sale, group_name=group_name, thumbnail_url=thumbnail_url)
            notified_count += 1
            logger.info(
                "[%s] Notified sale: %s (+R$ %d | Buyer: %s)",
                group_id,
                sale.item_name,
                sale.net_robux,
                sale.buyer_name,
            )
        except Exception as exc:
            logger.error("[%s] Failed to send notification for sale %s: %s", group_id, sale.id_hash, exc)

    return notified_count


def send_test_notification(config: Config) -> int:
    errors = config.validate_for_notifications()
    if errors:
        for err in errors:
            logger.error("Config error: %s", err)
        return 1

    first_group = config.roblox_group_ids[0] if config.roblox_group_ids else "0"
    group_name = config.group_name_override(first_group)
    if not group_name and first_group.isdigit() and first_group != "0":
        group_name = RobloxClient(first_group, "").fetch_group_name() or ""
    if not group_name:
        group_name = "Your Group"

    notifier = Notifier(config)
    sample_sale = Sale(
        id_hash="test-sale-preview",
        created=datetime.now(timezone.utc).isoformat(),
        buyer_id=1,
        buyer_name="RobloxPlayer",
        item_id=0,
        item_name="Test Sale Item",
        item_type="Asset",
        net_robux=50,
        is_pending=True,
        group_id=first_group,
    )

    logger.info("Sending test notification to Bark / Discord...")
    notifier.notify_sale(sample_sale, group_name=group_name)
    logger.info("Test notification sent.")
    return 0


def print_stats(config: Config) -> int:
    errors = config.validate_group_ids()
    if errors:
        for err in errors:
            logger.error("Config error: %s", err)
        return 1

    db = SalesDatabase(config.db_path)
    try:
        total_today_count = 0
        total_today_robux = 0
        total_7d_count = 0
        total_7d_robux = 0
        total_all_count = 0
        total_all_robux = 0

        for idx, group_id in enumerate(config.roblox_group_ids):
            if idx > 0:
                print("=" * 60)

            today = db.get_today_stats(group_id)
            last_7d = db.get_7d_stats(group_id)
            all_time = db.get_all_time_stats(group_id)
            recent = db.get_recent_sales(group_id, limit=10)

            total_today_count += today.count
            total_today_robux += today.total_robux
            total_7d_count += last_7d.count
            total_7d_robux += last_7d.total_robux
            total_all_count += all_time.count
            total_all_robux += all_time.total_robux

            label = config.group_name_override(group_id)
            header = f"{group_id} ({label})" if label else group_id
            print(f"Community ID : {header}")
            print(f"Today (UTC)  : {today.count:,} sale(s) | R$ {today.total_robux:,} net")
            print(f"Last 7 Days  : {last_7d.count:,} sale(s) | R$ {last_7d.total_robux:,} net")
            print(f"Recorded All : {all_time.count:,} sale(s) | R$ {all_time.total_robux:,} net")
            print("-" * 60)
            if not recent:
                print("No sales recorded yet.")
            else:
                print("Recent sales:")
                for s in recent:
                    print(f"  {s.created[:19]}Z | +R$ {s.net_robux:>5,} | {s.item_name} ({s.buyer_name})")

        if len(config.roblox_group_ids) > 1:
            print("=" * 60)
            print(f"Combined ({len(config.roblox_group_ids)} communities)")
            print(f"Today (UTC)  : {total_today_count:,} sale(s) | R$ {total_today_robux:,} net")
            print(f"Last 7 Days  : {total_7d_count:,} sale(s) | R$ {total_7d_robux:,} net")
            print(f"Recorded All : {total_all_count:,} sale(s) | R$ {total_all_robux:,} net")

        return 0
    finally:
        db.close()


def run_forever(config: Config, once: bool = False) -> int:
    errors = config.validate_for_polling()
    if errors:
        for err in errors:
            logger.error("Config error: %s", err)
        return 1

    db = SalesDatabase(config.db_path)
    clients = {
        group_id: RobloxClient(group_id=group_id, cookie=config.roblox_cookie)
        for group_id in config.roblox_group_ids
    }
    notifier = Notifier(config)

    stop_requested = False

    def handle_signal(signum: int, _frame: object) -> None:
        nonlocal stop_requested
        logger.info("Received signal %d — shutting down cleanly...", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    logger.info(
        "Starting Roblox Sales Tracker for %d community/communities (%s) | poll every %ds | bark=%s | discord=%s",
        len(config.roblox_group_ids),
        ", ".join(config.roblox_group_ids),
        config.poll_interval_seconds,
        "enabled" if config.bark_url else "disabled",
        "enabled" if config.discord_webhook_url else "disabled",
    )

    auth_broken_groups: set[str] = set()
    last_auth_alert_ts: dict[str, float] = {}
    consecutive_errors: dict[str, int] = {gid: 0 for gid in config.roblox_group_ids}
    needs_silent_sync: set[str] = set(config.roblox_group_ids) if not once else set()

    try:
        while not stop_requested:
            sleep_seconds = config.poll_interval_seconds
            cycle_had_error = False

            for group_id in config.roblox_group_ids:
                if stop_requested:
                    break
                client = clients[group_id]
                try:
                    if group_id in needs_silent_sync:
                        skipped = sync_backlog_silently(config, db, client)
                        needs_silent_sync.discard(group_id)
                        if skipped > 0:
                            logger.info(
                                "[%s] Startup sync: skipped %d missed sale(s). Watching for new sales...",
                                group_id,
                                skipped,
                            )
                        else:
                            logger.info("[%s] Startup sync complete. Watching for new sales...", group_id)
                    else:
                        run_poll_cycle(config, db, client, notifier)

                    consecutive_errors[group_id] = 0
                    if group_id in auth_broken_groups:
                        auth_broken_groups.discard(group_id)
                        notifier.notify_system(
                            title="Sales tracker recovered",
                            message=f"Authentication for community {group_id} is working again.",
                            urgent=False,
                            group_id=group_id,
                        )
                except AuthExpiredError as exc:
                    cycle_had_error = True
                    logger.error("[%s] Authentication error: %s", group_id, exc)
                    auth_broken_groups.add(group_id)
                    needs_silent_sync.add(group_id)
                    now = time.monotonic()
                    last_ts = last_auth_alert_ts.get(group_id)
                    if last_ts is None or (now - last_ts) >= AUTH_ALERT_COOLDOWN_SECONDS:
                        notifier.notify_system(
                            title="Roblox cookie expired",
                            message=(
                                f"Tracker for community {group_id} got HTTP 401/403.\n"
                                "Check ROBLOX_COOKIE in .env and make sure the alt has 'View group funds' permission."
                            ),
                            urgent=True,
                            group_id=group_id,
                        )
                        last_auth_alert_ts[group_id] = now
                    if len(auth_broken_groups) == len(config.roblox_group_ids):
                        sleep_seconds = max(sleep_seconds, 300)
                except RateLimitError as exc:
                    cycle_had_error = True
                    logger.warning("[%s] %s", group_id, exc)
                    sleep_seconds = max(sleep_seconds, exc.retry_after)
                    break
                except RobloxAPIError as exc:
                    cycle_had_error = True
                    consecutive_errors[group_id] += 1
                    needs_silent_sync.add(group_id)
                    backoff = min(300, config.poll_interval_seconds * min(consecutive_errors[group_id], 4))
                    logger.warning(
                        "[%s] Transient Roblox API error (attempt %d): %s — retrying in %ds",
                        group_id,
                        consecutive_errors[group_id],
                        exc,
                        backoff,
                    )
                    sleep_seconds = max(sleep_seconds, backoff)
                except Exception as exc:
                    cycle_had_error = True
                    consecutive_errors[group_id] += 1
                    needs_silent_sync.add(group_id)
                    logger.exception("[%s] Unexpected error during poll cycle: %s", group_id, exc)
                    sleep_seconds = max(sleep_seconds, min(300, config.poll_interval_seconds * 2))

            if once:
                return 1 if cycle_had_error else 0

            deadline = time.monotonic() + sleep_seconds
            while not stop_requested and time.monotonic() < deadline:
                time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))
    finally:
        db.close()
        logger.info("Tracker stopped.")

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Track Roblox community sales and push alerts to Bark & Discord.")
    parser.add_argument("--env", type=Path, default=Path(".env"), help="Path to .env config file (default: .env)")
    parser.add_argument("--test-notify", action="store_true", help="Send a test sale notification and exit")
    parser.add_argument("--once", action="store_true", help="Run a single poll cycle and exit")
    parser.add_argument("--stats", action="store_true", help="Show recorded sales totals and recent sales")
    args = parser.parse_args(argv)

    config = Config.from_env(args.env)

    if args.test_notify:
        return send_test_notification(config)
    if args.stats:
        return print_stats(config)
    return run_forever(config, once=args.once)


if __name__ == "__main__":
    sys.exit(main())
