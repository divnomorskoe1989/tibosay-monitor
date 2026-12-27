#!/usr/bin/env python3
"""TiboSay status → Telegram. Python 3.10+, standard library only."""
import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API = "https://tibosay.com/api/codex/v1/status"
SITE = "https://tibosay.com/"
MSK = timezone(timedelta(hours=3))
THRESHOLD = 80


def utc(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else None
    except ValueError:
        return None


def msk(dt):
    return dt.astimezone(MSK).strftime("%d.%m.%Y %H:%M МСК")


def source(record):
    info = record.get("source") or {}
    url = info.get("url", "")
    return url if re.fullmatch(r"https://(?:x|twitter)\.com/thsottiaux/status/\d+", url) else SITE


def record_id(record):
    val = record.get("cycle_id") or record.get("id")
    if not isinstance(val, str) or not val:
        raise ValueError("Missing reset identity")
    return val


def json_request(req):
    # Never include the request URL in errors: Telegram URLs contain the bot token.
    try:
        with urlopen(req, timeout=20) as response:
            return json.loads(response.read(2_000_000))
    except HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError, ValueError):
        raise RuntimeError("Network error or invalid JSON") from None


def fetch():
    return json_request(Request(API, headers={
        "Accept": "application/json", "User-Agent": "Personal-TiboSay-Monitor/1.0"
    }))


def send_telegram(message):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]+", token) or not chat:
        raise RuntimeError("Configure TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID")
    payload = json.dumps({"chat_id": chat, "text": message,
                          "link_preview_options": {"is_disabled": True}}).encode()
    reply = json_request(Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload, headers={"Content-Type": "application/json"}, method="POST"
    ))
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise RuntimeError("Telegram did not confirm delivery")


def load_state(path):
    if not path.exists():
        return {"version": 1, "initialized": False, "seen": [], "last_regular": None}
    state = json.loads(path.read_text(encoding="utf-8"))
    if (state.get("version") != 1 or not isinstance(state.get("seen"), list)
            or not isinstance(state.get("initialized"), bool)
            or any(not isinstance(x, str) for x in state["seen"])):
        raise ValueError("Unsupported or damaged state")
    return state


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
        f.write("\n")
        temp = f.name
    os.replace(temp, path)


def inspect(payload, state, now):
    """Return candidate alerts. Mutates only the baseline and last regular cycle."""
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("oracle"), dict):
        raise ValueError("Unexpected TiboSay schema: data.oracle missing")
    if "latest_reset" not in data or "scheduled_reset" not in data:
        raise ValueError("Unexpected TiboSay schema: reset fields missing")
    latest = data["latest_reset"]
    scheduled = data["scheduled_reset"]
    oracle = data["oracle"]
    if any(v is not None and not isinstance(v, dict) for v in (latest, scheduled)):
        raise ValueError("Unexpected reset record")
    events = []
    first = not state["initialized"]
    if latest and latest.get("reset_type") == "regular" and latest.get("status") == "executed":
        cycle = record_id(latest)
        key = "executed:" + cycle
        when = utc(latest.get("announced_at"))
        if not when:
            raise ValueError("Invalid execution timestamp")
        state["last_regular"] = cycle
        if first:
            # No stale retrospective notification on the initial run.
            state["seen"].append(key)
        else:
            events.append((key, f"✅ Codex: сброс зафиксирован TiboSay\n"
                           f"Сообщение: {msk(when)}\n"
                           f"Это массовый сброс по классификации сервиса; не гарантия для каждого аккаунта.\n"
                           f"Источник: {source(latest)}"))
    state["initialized"] = True

    if scheduled and scheduled.get("reset_type") == "regular" and scheduled.get("status") == "scheduled":
        deadline = utc(scheduled.get("scheduled_for"))
        if not deadline:
            raise ValueError("Invalid scheduled timestamp")
        if deadline > now and not oracle.get("scheduledOverdue"):
            key = "scheduled:" + deadline.isoformat()
            events.append((key, f"📅 Codex: анонсирован сброс (по данным TiboSay)\n"
                           f"Обещанный срок: до {msk(deadline)}\n"
                           f"Это анонс, не факт проведения.\nИсточник: {source(scheduled)}"))
        # Never duplicate an announcement as an Oracle forecast.
        return events

    # Ignore banked/manual credits and expired scheduled windows.
    if oracle.get("mode") == "scheduled" or oracle.get("scheduledOverdue"):
        return events
    watch = data.get("active_watch")
    if scheduled and scheduled.get("reset_type") != "regular":
        return events
    if isinstance(watch, dict) and watch.get("reset_type") not in (None, "regular"):
        return events
    chance = oracle.get("chance24h")
    end = utc(oracle.get("windowEndUtc"))
    start = utc(oracle.get("windowStartUtc"))
    updated = utc(oracle.get("updatedAt"))
    cycle = state.get("last_regular")
    if (cycle and type(chance) in (int, float) and THRESHOLD <= chance <= 100
            and updated and now - timedelta(hours=2) <= updated <= now + timedelta(minutes=5)
            and (end is None or end > now)):
        # Once per regular reset cycle, not for each percentage fluctuation.
        key = "forecast:" + cycle
        window = (f"\nОкно Oracle: {msk(start)} — {msk(end)}" if start and end else "")
        events.append((key, f"🔮 Codex: прогноз Oracle, не подтверждение\n"
                       f"Оценка на 24 часа: {chance:g}%{window}\n"
                       f"Независимый прогноз TiboSay, не официальный анонс.\n{SITE}"))
    return events


def run(payload, path, now, sender=send_telegram, dry_run=False):
    state = load_state(path)
    events = inspect(payload, state, now)
    seen = set(state["seen"])
    sent = 0
    # Persist baseline before delivery; a failed delivery is not marked as sent.
    if not dry_run:
        if not path.exists() or load_state(path) != state:
            save_state(path, state)
    for key, message in events:
        if key in seen:
            continue
        if dry_run:
            print(message)
        else:
            sender(message)
            state["seen"].append(key)
            save_state(path, state)
        seen.add(key)
        sent += 1
    print(f"{'Would send' if dry_run else 'Sent'}: {sent}")
    return sent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path("state.json"))
    parser.add_argument("--fixture", type=Path, help="Read JSON fixture instead of live API")
    parser.add_argument("--dry-run", action="store_true", help="No Telegram call or state change")
    parser.add_argument("--now", help="Override clock for fixture tests (ISO 8601)")
    args = parser.parse_args()
    try:
        now = utc(args.now) if args.now else datetime.now(timezone.utc)
        if now is None:
            raise ValueError("Invalid --now")
        payload = json.loads(args.fixture.read_text(encoding="utf-8")) if args.fixture else fetch()
        run(payload, args.state, now, dry_run=args.dry_run)
    except (ValueError, RuntimeError, OSError, TypeError, AttributeError) as exc:
        # Keep error logs clear of secrets and untrusted response bodies.
        detail = f": {exc}" if isinstance(exc, RuntimeError) else ""
        print(f"Monitor failed: {type(exc).__name__}{detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
