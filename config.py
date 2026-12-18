"""Configuration loader for the Roblox Community Sales Tracker."""

from __future__ import annotations

import os
import urllib.parse
from dataclasses import dataclass
from pathlib import Path


def load_dotenv(env_path: Path) -> None:
    """Load key=value pairs from a .env file without overriding existing env vars."""
    if not env_path.is_file():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _parse_int(value: str, default: int, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        parsed = int(value.strip())
    except (ValueError, AttributeError):
        parsed = default
    if minimum is not None and parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def _normalize_bark_url(raw_url: str) -> str:
    """Strip placeholder path segments (e.g. /title/body) copied from the Bark app."""
    cleaned = raw_url.strip().rstrip("/")
    if not cleaned:
        return ""
    parsed = urllib.parse.urlsplit(cleaned)
    if not parsed.scheme or not parsed.netloc:
        return cleaned

    segments = [seg for seg in parsed.path.split("/") if seg]
    if not segments:
        return cleaned

    if parsed.netloc.lower() == "api.day.app":
        base_path = f"/{segments[0]}"
        return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, base_path, "", ""))

    lower_segs = [seg.lower() for seg in segments]
    if len(segments) >= 3 and lower_segs[-3:] == ["title", "subtitle", "body"]:
        segments = segments[:-3]
    elif len(segments) >= 2 and lower_segs[-2:] == ["title", "body"]:
        segments = segments[:-2]

    base_path = "/" + "/".join(segments)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, base_path, "", ""))


def _parse_group_ids(raw: str) -> tuple[str, ...]:
    seen: set[str] = set()
    ids: list[str] = []
    for part in raw.replace("\n", ",").split(","):
        gid = part.strip()
        if gid and gid not in seen:
            seen.add(gid)
            ids.append(gid)
    return tuple(ids)


def _parse_group_names(raw_names: str, raw_single_name: str, group_ids: tuple[str, ...]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for entry in raw_names.split(","):
        entry = entry.strip()
        if not entry or ":" not in entry:
            continue
        gid, name = entry.split(":", 1)
        gid = gid.strip()
        name = name.strip()
        if gid and name:
            mapping[gid] = name

    single = raw_single_name.strip()
    if single and len(group_ids) == 1 and group_ids[0] not in mapping:
        mapping[group_ids[0]] = single
    return mapping


@dataclass(frozen=True)
class Config:
    roblox_group_ids: tuple[str, ...]
    roblox_group_names: dict[str, str]
    roblox_cookie: str
    poll_interval_seconds: int
    bark_url: str
    bark_sound: str
    bark_group: str
    bark_level: str
    bark_volume: int | None
    discord_webhook_url: str
    min_robux_alert: int
    max_alert_age_minutes: int
    db_path: Path

    def sales_page_url(self, group_id: str | None = None) -> str:
        target = group_id or (self.roblox_group_ids[0] if self.roblox_group_ids else "")
        return f"https://www.roblox.com/communities/configure?id={target}#!/revenue/sales"

    def group_name_override(self, group_id: str) -> str:
        return self.roblox_group_names.get(group_id, "")

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> "Config":
        resolved_env = (env_file or Path(".env")).resolve()
        load_dotenv(resolved_env)

        raw_db_path = Path(os.environ.get("DB_PATH", "data/sales.db").strip() or "data/sales.db")
        if str(raw_db_path) != ":memory:" and not raw_db_path.is_absolute():
            raw_db_path = resolved_env.parent / raw_db_path

        cookie = os.environ.get("ROBLOX_COOKIE", "").strip()
        if cookie.startswith(".ROBLOSECURITY="):
            cookie = cookie[len(".ROBLOSECURITY="):].strip()

        raw_bark_volume = os.environ.get("BARK_VOLUME", "").strip()
        bark_volume = (
            _parse_int(raw_bark_volume, default=5, minimum=0, maximum=10)
            if raw_bark_volume
            else None
        )

        raw_group_ids = os.environ.get("ROBLOX_GROUP_IDS", "").strip() or os.environ.get("ROBLOX_GROUP_ID", "").strip()
        group_ids = _parse_group_ids(raw_group_ids)
        group_names = _parse_group_names(
            os.environ.get("ROBLOX_GROUP_NAMES", ""),
            os.environ.get("ROBLOX_GROUP_NAME", ""),
            group_ids,
        )

        return cls(
            roblox_group_ids=group_ids,
            roblox_group_names=group_names,
            roblox_cookie=cookie,
            poll_interval_seconds=_parse_int(
                os.environ.get("POLL_INTERVAL_SECONDS", "15"),
                default=15,
                minimum=10,
                maximum=3600,
            ),
            bark_url=_normalize_bark_url(os.environ.get("BARK_URL", "")),
            bark_sound=os.environ.get("BARK_SOUND", "").strip(),
            bark_group=os.environ.get("BARK_GROUP", "Sales").strip() or "Sales",
            bark_level=os.environ.get("BARK_LEVEL", "timeSensitive").strip() or "timeSensitive",
            bark_volume=bark_volume,
            discord_webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", "").strip(),
            min_robux_alert=_parse_int(
                os.environ.get("MIN_ROBUX_ALERT", "0"),
                default=0,
                minimum=0,
            ),
            max_alert_age_minutes=_parse_int(
                os.environ.get("MAX_ALERT_AGE_MINUTES", "2"),
                default=2,
                minimum=0,
            ),
            db_path=raw_db_path,
        )

    def validate_group_ids(self) -> list[str]:
        if not self.roblox_group_ids:
            return ["ROBLOX_GROUP_IDS (or ROBLOX_GROUP_ID) is required (one or more comma-separated numeric group IDs)."]
        invalid = [gid for gid in self.roblox_group_ids if not gid.isdigit()]
        if invalid:
            return [f"Invalid non-numeric Roblox group ID(s): {', '.join(invalid)}"]
        return []

    def validate_for_polling(self) -> list[str]:
        errors = self.validate_group_ids()
        if not self.roblox_cookie:
            errors.append("ROBLOX_COOKIE is required (use a dedicated read-only alt account cookie).")
        errors.extend(self.validate_for_notifications())
        return errors

    def validate_for_notifications(self) -> list[str]:
        errors: list[str] = []
        if not self.bark_url and not self.discord_webhook_url:
            errors.append("Configure at least one notification target: BARK_URL or DISCORD_WEBHOOK_URL.")
        if self.bark_url and not self.bark_url.startswith(("http://", "https://")):
            errors.append("BARK_URL must start with http:// or https://.")
        if self.discord_webhook_url and not self.discord_webhook_url.startswith(("http://", "https://")):
            errors.append("DISCORD_WEBHOOK_URL must start with http:// or https://.")
        return errors
