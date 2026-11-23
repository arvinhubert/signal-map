#!/usr/bin/env python3
"""
listen_store.py — listening + durable storage for the Signal Map.

Reads `live_data.json` (produced by livescan.swift) on a short loop, and:

  1. STORES every scan into `signal_history.sqlite` (durable time-series) and
     appends a human-readable line to `signal_history.jsonl` (export/analysis).
  2. COMPUTES a rolling baseline (median over a recent window, from the DB) per SSID.
  3. DETECTS a sustained traffic-attenuation ("something is blocking the path")
     from the live RSSI delta against that baseline — 5 GHz is trust-weighted.
  4. WRITES `live_state.json` with the current path-health + storage stats, which
     wifi_map_live.html polls to render the honest "path attenuated" layer.

Stays unprivileged (stdlib only: sqlite3, json, statistics). No sudo, no scanner
changes. The scan producer (livescan.swift) is untouched.

Run as a long-lived listener:
    python3 listen_store.py            # loops forever
"""

import json
import os
import sqlite3
import statistics
import time
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
SCAN_FILE = os.path.join(HERE, "live_data.json")
STATE_FILE = os.path.join(HERE, "live_state.json")
DB_FILE = os.path.join(HERE, "signal_history.sqlite")
JSONL_FILE = os.path.join(HERE, "signal_history.jsonl")

# Tunables — honest tuning so a single blip is noise, a sustained drop is real.
BASELINE_WINDOW_SEC = 600     # how far back the baseline window looks (10 min)
BASELINE_MIN_SAMPLES = 8       # need enough history before we trust a baseline
BASELINE_MAX_SAMPLES = 40      # never use more than this many points
ATTEN_TRIGGER_DB = 8.0         # must drop AT LEAST this many dB below baseline
RESTORE_DB = 3.0               # drop must recover within this many dB to clear
ATTEN_STREAK_REQUIRED = 2     # sustained for this many consecutive reads
LOOP_SEC = 3                   # must not exceed the scan cadence (page polls at 3 s)

# SSID -> router identity (mirror of the page's `identify()`).
def router_of(ssid):
    s = str(ssid).lower()
    if "parafiber" in s:
        return "PF"
    if "tp-link" in s:
        return "TP"
    if "wirelessnet" in s:
        return "WN"
    return None


def ghz_of(ch):
    try:
        c = int(ch)
    except (TypeError, ValueError):
        return None
    if c >= 36:
        return 5
    if c <= 14:
        return 2.4
    return 6


def fmt_ts(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%H:%M:%S")


def read_scan():
    """Read live_data.json safely — skip a partial write rather than crash."""
    try:
        with open(SCAN_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None


def init_db(con):
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            ssid TEXT NOT NULL,
            ch INTEGER,
            rssi REAL NOT NULL,
            dist REAL,
            router TEXT
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            ssid TEXT,
            router TEXT,
            kind TEXT,
            delta REAL,
            baseline REAL,
            ghz REAL
        )
        """
    )
    con.commit()


def store_snapshot(con, data):
    """Append each AP in the snapshot to the durable store. Returns row count."""
    ts = float(data.get("ts") or time.time())
    rows = []
    for a in data.get("aps", []):
        rows.append(
            (
                ts,
                a.get("ssid"),
                a.get("ch"),
                float(a.get("rssi", 0)),
                float(a.get("dist", 0)),
                router_of(a.get("ssid")),
            )
        )
    if rows:
        con.executemany(
            "INSERT INTO samples (ts, ssid, ch, rssi, dist, router) VALUES (?,?,?,?,?,?)",
            rows,
        )
        con.commit()
        with open(JSONL_FILE, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps({"ts": r[0], "ssid": r[1], "ch": r[2],
                                    "rssi": r[3], "dist": r[4], "router": r[5]}) + "\n")
    return len(rows)


def baseline_for(con, ssid, ch, now):
    """Median RSSI for THIS ssid+channel over the recent window (robust to a single spike).

    A single SSID is often broadcast on several physically distinct radios
    (e.g. a hidden 5 GHz SSID on both ch 56 and ch 149, or ParaFiber on 2.4 GHz
    and 5 GHz). Keying on (ssid, ch) keeps each radio's path independent so a
    strong reading from one radio never clears a real attenuation on another.
    """
    cur = con.execute(
        "SELECT rssi FROM samples WHERE ssid = ? AND ch = ? AND ts >= ? "
        "ORDER BY ts DESC LIMIT ?",
        (ssid, ch, now - BASELINE_WINDOW_SEC, BASELINE_MAX_SAMPLES),
    )
    vals = [row[0] for row in cur.fetchall()]
    if len(vals) < BASELINE_MIN_SAMPLES:
        return None, len(vals)
    return statistics.median(vals), len(vals)


class Detector:
    """Per-SSID streak state so a single dip doesn't false-trigger."""

    def __init__(self):
        self.streak = {}  # ssid -> {"low":int,"on":bool,"baseline":float}

    def evaluate(self, con, aps):
        now = time.time()
        paths = []
        for a in aps:
            ssid = a.get("ssid")
            ch = a.get("ch")
            key = (ssid, ch)  # a distinct physical radio; keep each path independent
            base, n = baseline_for(con, ssid, ch, now)
            rssi = float(a.get("rssi", 0))
            delta = round(rssi - base, 1) if base is not None else None
            ghz = ghz_of(ch)
            st = self.streak.setdefault(key, {"low": 0, "on": False, "baseline": None})
            if delta is not None:
                if delta <= -ATTEN_TRIGGER_DB:
                    st["low"] += 1
                elif delta >= -RESTORE_DB:
                    st["low"] = 0
                    st["on"] = False
                if st["low"] >= ATTEN_STREAK_REQUIRED and base is not None:
                    if not st["on"]:
                        con.execute(
                            "INSERT INTO events (ts, ssid, router, kind, delta, baseline, ghz) "
                            "VALUES (?,?,?,?,?,?,?)",
                            (now, ssid, router_of(ssid), "attenuated",
                             delta, base, ghz),
                        )
                        con.commit()
                    st["on"] = True
                    st["baseline"] = base
            paths.append({
                "ssid": ssid,
                "ch": a.get("ch"),
                "router": router_of(ssid),
                "rssi": rssi,
                "baseline": round(base, 1) if base is not None else None,
                "delta": delta,
                "samples": n,
                "attenuated": st["on"],
                "ghz": ghz,
            })
        return paths


def storage_stats(con):
    cur = con.execute("SELECT COUNT(*), COALESCE(MIN(ts),0), COALESCE(MAX(ts),0) FROM samples")
    n, oldest, newest = cur.fetchone()
    cur = con.execute("SELECT COUNT(*) FROM events WHERE kind = 'attenuated'")
    (ev,) = cur.fetchone()
    window = (newest - oldest) if newest > oldest else 0
    return {
        "file": os.path.basename(DB_FILE),
        "samples": int(n),
        "events": int(ev),
        "oldest": oldest,
        "newest": newest,
        "window_sec": int(window),
    }


def main():
    con = sqlite3.connect(DB_FILE)
    init_db(con)
    det = Detector()
    print("listen_store: listening + storing →", DB_FILE, flush=True)
    while True:
        data = read_scan()
        if data:
            store_snapshot(con, data)
            paths = det.evaluate(con, data.get("aps", []))
            state = {
                "ts": time.time(),
                "generated": fmt_ts(time.time()),
                "store": storage_stats(con),
                "paths": paths,
            }
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f)
            flagged = ["%s (ch %s)" % (p["ssid"], p["ch"]) for p in paths if p["attenuated"]]
            if flagged:
                print("  [%s] attenuating: %s" % (state["generated"], ", ".join(flagged)), flush=True)
        time.sleep(LOOP_SEC)


if __name__ == "__main__":
    main()
