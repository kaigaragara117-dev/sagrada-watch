#!/usr/bin/env python3
"""
Sagrada Familia resale watcher (Dec 19-21, 2026)

Data source: Sagrada Watcher (https://www.sagradawatcher.com/) public data,
CC BY 4.0. This script never touches the official ticket shop.

Requires only Python 3.8+ (standard library). Run:
    python3 sagrada_watch.py
Stop with Ctrl+C.
"""

import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
    MADRID = ZoneInfo("Europe/Madrid")
except Exception:  # very old Python / missing tzdata
    MADRID = None

# ======================= Settings =======================
TARGET_DATES = {"2026-12-19", "2026-12-20", "2026-12-21"}
TIME_FROM = "09:00"            # local Barcelona time, inclusive
TIME_TO = "16:00"              # inclusive

# Phone push via ntfy (free). Install the "ntfy" app, subscribe to this topic.
# Pick a long, hard-to-guess name: anyone who knows it can read the alerts.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "kai-sagrada-x7q2m9")
NTFY_SERVER = "https://ntfy.sh"

# Also alert when a target date gets tickets back but the JSON gives no time
# (per-date entries have no time breakdown; times appear only in
# "openings_this_week").
NOTIFY_UNKNOWN_TIME = True

POLL_SECONDS = 150             # ~2.5 min; the source refreshes every few min
JITTER_SECONDS = 20
MAX_BACKOFF_SECONDS = 900      # back off up to 15 min on errors
STOP_AFTER = "2026-12-21T23:59:59"   # Barcelona time

DATA_URL = "https://www.sagradawatcher.com/availability.json"
ATTRIBUTION = "Data: Sagrada Watcher (sagradawatcher.com)"
USER_AGENT = "personal-sagrada-watch/1.0 (single user, ~1 req per 2.5 min)"
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "sagrada_watch_state.json")
# ========================================================


def now_madrid():
    if MADRID:
        return datetime.now(MADRID)
    return datetime.now(timezone.utc)


def log(msg):
    print(f"[{now_madrid():%m-%d %H:%M:%S}] {msg}", flush=True)


def in_window(t):
    t = (t or "")[:5]
    return TIME_FROM <= t <= TIME_TO


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            s = json.load(f)
            s["seen_openings"] = set(s.get("seen_openings", []))
            return s
    except (FileNotFoundError, ValueError):
        return None


def save_state(s):
    out = dict(s)
    out["seen_openings"] = sorted(s["seen_openings"])
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)


def notify(title, body):
    log(f"ALERT: {title} | {body}")
    print("\a", end="", flush=True)  # terminal bell
    # Phone push via ntfy
    if NTFY_TOPIC and "CHANGE-ME" not in NTFY_TOPIC:
        try:
            req = urllib.request.Request(
                f"{NTFY_SERVER}/{NTFY_TOPIC}",
                data=f"{body}\n{ATTRIBUTION}".encode("utf-8"),
                headers={
                    "Title": title.encode("utf-8").decode("latin-1", "ignore")
                    or "Sagrada",
                    "Priority": "urgent",
                    "Tags": "rotating_light",
                    "Click": "https://tickets.sagradafamilia.org/en/1-individual/4375-sagrada-familia",
                },
                method="POST",
            )
            urllib.request.urlopen(req, timeout=15).read()
        except Exception as e:
            log(f"ntfy push failed: {e}")
    # Desktop notification (macOS)
    if sys.platform == "darwin":
        safe = body.replace('"', "'")
        os.system(f'osascript -e \'display notification "{safe}" '
                  f'with title "Sagrada" sound name "Glass"\'')


class Fetcher:
    def __init__(self):
        self.etag = None
        self.last_modified = None
        self.last_generated = None

    def get(self):
        """Return parsed JSON, or None if unchanged."""
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self.etag:
            headers["If-None-Match"] = self.etag
        if self.last_modified:
            headers["If-Modified-Since"] = self.last_modified
        req = urllib.request.Request(DATA_URL, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                self.etag = r.headers.get("ETag") or self.etag
                self.last_modified = r.headers.get("Last-Modified") or self.last_modified
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None
            raise
        gen = data.get("generated_at")
        if gen and gen == self.last_generated:
            return None
        self.last_generated = gen
        return data


def check(data, state):
    """Compare new data with saved state; return list of (title, body)."""
    alerts = []
    first_run = state is None
    if first_run:
        state = {"date_came_back": {}, "seen_openings": set()}

    # 1) Openings with a specific time
    new_window_dates = set()
    for o in data.get("openings_this_week") or []:
        d, t = o.get("date"), (o.get("time") or "")[:5]
        if d not in TARGET_DATES:
            continue
        key = f"{d}|{t}|{o.get('last_came_back_at')}"
        if key in state["seen_openings"]:
            continue
        state["seen_openings"].add(key)
        if first_run or not in_window(t):
            continue
        new_window_dates.add(d)
        n = o.get("tickets_came_back")
        alerts.append((
            f"Sagrada: {d[5:]} {t} came back!",
            f"{d} {t} の枠が再販売されました"
            + (f"(累計{n}枚)" if n is not None else "")
            + "。すぐ公式サイトで確認を!",
        ))

    # 2) Per-date "tickets came back" (no time info)
    for e in data.get("dates") or []:
        d = e.get("date")
        if d not in TARGET_DATES:
            continue
        cur = e.get("last_came_back_at")
        prev = state["date_came_back"].get(d)
        state["date_came_back"][d] = cur
        if first_run or not cur or cur == prev:
            continue
        if d in new_window_dates or not NOTIFY_UNKNOWN_TIME:
            continue
        alerts.append((
            f"Sagrada: {d[5:]} tickets came back",
            f"{d} にチケットが戻りました(時間帯は不明、status={e.get('status')})。"
            "9〜16時台か公式サイトで確認を!",
        ))

    if first_run:
        summary = []
        for e in data.get("dates") or []:
            if e.get("date") in TARGET_DATES:
                summary.append(f"{e['date']}={e.get('status')}")
        log("Baseline saved (no alerts on first run): " + ", ".join(summary))
    return state, alerts


def main():
    stop_at = datetime.fromisoformat(STOP_AFTER)
    if MADRID:
        stop_at = stop_at.replace(tzinfo=MADRID)
    if "CHANGE-ME" in NTFY_TOPIC:
        log("NOTE: NTFY_TOPIC is not set, so phone push is off "
            "(alerts show here only).")
    log(f"Watching {sorted(TARGET_DATES)} {TIME_FROM}-{TIME_TO} | {ATTRIBUTION}")

    fetcher = Fetcher()
    state = load_state()
    backoff = POLL_SECONDS
    while True:
        if MADRID and now_madrid() > stop_at:
            log("Past Dec 21. Stopping.")
            return
        try:
            data = fetcher.get()
            if data is None:
                log("No change.")
            else:
                state, alerts = check(data, state)
                save_state(state)
                for title, body in alerts:
                    notify(title, body)
                if not alerts:
                    log("Checked: nothing new for target dates/times.")
            backoff = POLL_SECONDS
            wait = POLL_SECONDS + random.uniform(-JITTER_SECONDS, JITTER_SECONDS)
        except urllib.error.HTTPError as e:
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
            retry = e.headers.get("Retry-After") if e.headers else None
            wait = int(retry) if retry and retry.isdigit() else backoff
            log(f"HTTP {e.code}; waiting {int(wait)}s")
        except Exception as e:
            backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
            wait = backoff
            log(f"Error: {e}; waiting {int(wait)}s")
        time.sleep(max(60, wait))


def run_once():
    """One check, for GitHub Actions (state kept in sagrada_watch_state.json)."""
    if MADRID and now_madrid() > datetime.fromisoformat(STOP_AFTER).replace(tzinfo=MADRID):
        log("Past Dec 21. Nothing to do.")
        return
    data = Fetcher().get()
    state, alerts = check(data, load_state())
    save_state(state)
    for title, body in alerts:
        notify(title, body)
    if not alerts:
        log("Checked: nothing new for target dates/times.")


if __name__ == "__main__":
    if "--once" in sys.argv:
        run_once()
        sys.exit(0)
    try:
        main()
    except KeyboardInterrupt:
        log("Stopped.")
