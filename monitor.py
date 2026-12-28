#!/usr/bin/env python3
"""TiboSay status → Telegram. Python 3.10+, standard library only."""
import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://tibosay.com/api/codex/v1/status"
HISTORY = "https://tibosay.com/api/codex/v1/resets"
SITE = "https://tibosay.com/"
MSK = timezone(timedelta(hours=3))
THRESHOLD = 80
FIRST_LOOKBACK = timedelta(hours=12)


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


def fetch(url=API):
    request = Request(url, headers={
        "Accept": "application/json", "User-Agent": "Personal-TiboSay-Monitor/2.0"
    })
    # Retry only idempotent API reads, never a Telegram POST with unknown outcome.
    for delay in (1, 3, None):
        try:
            return json_request(request)
        except RuntimeError:
            if delay is None:
                raise
            time.sleep(delay)


def fetch_history(since):
    """Read newest-first pages until a record predates the recovery window."""
    records, cursors = [], set()
    query = {"limit": 20}
    for _ in range(5):
        payload = fetch(HISTORY + "?" + urlencode(query))
        page = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(page, list) or not all(isinstance(r, dict) for r in page):
            raise ValueError("Invalid history page")
        dates = [utc(r.get("announced_at")) for r in page]
        if None in dates:
            raise ValueError("Invalid history timestamp")
        records.extend(page)
        pagination = payload.get("pagination")
        if not isinstance(pagination, dict) or type(pagination.get("has_more")) is not bool:
            raise ValueError("Invalid history pagination")
        if not pagination["has_more"] or (dates and min(dates) < since):
            return records
        cursor = pagination.get("next_cursor")
        if not isinstance(cursor, str) or not cursor or cursor in cursors:
            raise ValueError("Invalid history cursor")
        query["cursor"] = cursor
        cursors.add(cursor)
    raise ValueError("Too many history pages")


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
    if (not isinstance(state, dict) or state.get("version") != 1
            or not isinstance(state.get("seen"), list)
            or not isinstance(state.get("initialized"), bool)
            or any(k in state and not utc(state[k])
                   for k in ("monitor_from", "history_from", "last_regular_at"))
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


def recovery_start(state, now):
    return utc(state.get("history_from")) or utc(state.get("monitor_from")) or now - FIRST_LOOKBACK


def execution_events(latest, history, state, now):
    """Process missed cycles chronologically, even if a banked credit is latest."""
    since = recovery_start(state, now)
    state.setdefault("monitor_from", since.isoformat())
    records = []
    for record in [*history, latest]:
        if not record or record.get("reset_type") != "regular" or record.get("status") != "executed":
            continue
        when = utc(record.get("announced_at"))
        if not when or when > now + timedelta(minutes=5):
            raise ValueError("Invalid execution timestamp")
        records.append((when, record_id(record), record))
    events = []
    for when, cycle, record in sorted(records, key=lambda row: row[0]):
        previous = utc(state.get("last_regular_at"))
        if not previous or when >= previous:
            state["last_regular"] = cycle
            state["last_regular_at"] = when.isoformat()
        if when < since:
            continue
        delayed = "Уведомление с задержкой. " if now - when >= timedelta(hours=1) else ""
        events.append(("executed:" + cycle, f"✅ Codex: сброс зафиксирован TiboSay\n"
                       f"{delayed}Сообщение от {msk(when)}\n"
                       f"Это массовый сброс по классификации сервиса. "
                       f"Для конкретного аккаунта результат может отличаться.\n"
                       f"Источник: {source(record)}"))
    return events


def inspect(payload, state, now, history=()):
    """Find candidate alerts. Only a confirmed send may add a key to seen."""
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
    events = execution_events(latest, history, state, now)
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


def run(payload, path, now, sender=send_telegram, dry_run=False, history=None):
    state = load_state(path)
    events = inspect(payload, state, now, history or ())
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
    if not dry_run and history is not None:
        # Advance only after a complete history scan and all confirmed deliveries.
        # Re-read at least the previous UTC day for late records and API cache skew.
        overlap = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
        next_start = max(recovery_start(state, now), overlap).isoformat()
        if state.get("history_from") != next_start:
            state["history_from"] = next_start
            save_state(path, state)
    print(f"{'Would send' if dry_run else 'Sent'}: {sent}")
    return sent


def poll(path, now, sender=send_telegram, dry_run=False):
    state = load_state(path)
    payload = fetch()
    history = None
    try:
        history = fetch_history(recovery_start(state, now))
        print(f"TiboSay history OK: {len(history)} records")
    except (RuntimeError, ValueError):
        print("::warning::History unavailable. Checking live status without advancing history.",
              file=sys.stderr)
    sent = run(payload, path, now, sender=sender, dry_run=dry_run, history=history)
    print(f"TiboSay status OK: {msk(now)}")
    if history is None:
        raise RuntimeError("History check failed. Retry on next poll.")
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
        if args.fixture:
            payload = json.loads(args.fixture.read_text(encoding="utf-8"))
            run(payload, args.state, now, dry_run=args.dry_run)
        else:
            poll(args.state, now, dry_run=args.dry_run)
    except (ValueError, RuntimeError, OSError, TypeError, AttributeError) as exc:
        # Keep error logs clear of secrets and untrusted response bodies.
        detail = f": {exc}" if isinstance(exc, RuntimeError) else ""
        print(f"Monitor failed: {type(exc).__name__}{detail}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
