#!/usr/bin/env python3
"""
listen_store.py — listening + durable storage for the Signal Map.

Reads `live_data.json` (produced by livescan.swift) on a short loop, and:

  1. STORES every scan into the location's `signal_<loc>.sqlite` (durable time-series) and
     appends a human-readable line to the location's `signal_<loc>.jsonl` (export/analysis).
  2. COMPUTES a rolling baseline (median over a recent window, from the DB) per SSID.
  3. DETECTS a sustained traffic-attenuation ("something is blocking the path")
     from the live RSSI delta against that baseline — 5 GHz is trust-weighted.
  4. WRITES `live_state_<loc>.json` with the current path-health + storage stats for
     the DETECTED location, which wifi_map_live.html polls to render the honest
     "path attenuated" layer.

Stays unprivileged (stdlib only: sqlite3, json, statistics, fnmatch). No sudo, no scanner
changes. The scan producer (livescan.swift) is untouched.

Run as a long-lived listener:
    python3 listen_store.py            # loops forever

Locations (switchable signal map):
    The on-air SSIDs are mapped to places via the shared facts manifest
    `locations.json` (schema: { "locations": [ { "id", "name", "subnet",
    "ssidSignatures", "routerIds", "data": { "stateFile", "dbFile", "jsonl" } } ] }).
    The listener detects the active location from the scan, then routes all writes
    for that location into its own files:
        live_state_<stateFile>.json, signal_<dbFile>.sqlite, signal_<jsonl>.jsonl
    When nothing matches, the location-less fallback (stem `unknown`) is used and the
    legacy files are never touched.
"""

import fnmatch
import json
import os
import sqlite3
import statistics
import time
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
SCAN_FILE = os.path.join(HERE, "live_data.json")
STATE_FILE = os.path.join(HERE, "live_state.json")        # superseded legacy default
DB_FILE = os.path.join(HERE, "signal_history.sqlite")    # superseded legacy default
JSONL_FILE = os.path.join(HERE, "signal_history.jsonl")  # superseded legacy default
LOCATIONS_FILE = os.path.join(HERE, "locations.json")
UNKNOWN_STEM = "unknown"                                  # fallback stems when loc is null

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


def _as_location_list(locations=None, manifest_path=None):
    """Accept a location id, a location dict, a list of locations, a manifest path, or None."""
    if locations is None and manifest_path is None:
        return load_locations()
    if isinstance(locations, (str, os.PathLike)):
        return load_locations(str(locations))
    if isinstance(locations, dict):
        lst = locations.get("locations")
        return list(lst) if isinstance(lst, list) else []
    if isinstance(locations, list):
        return [l for l in locations if isinstance(l, dict)]
    return load_locations(manifest_path)


def load_locations(path=None):
    """Load + structurally validate the shared facts manifest (locations.json)."""
    p = LOCATIONS_FILE if not path else os.path.abspath(os.path.expanduser(str(path)))
    with open(p, "r", encoding="utf-8") as f:
        doc = json.load(f)
    locs = doc.get("locations") if isinstance(doc, dict) else None
    locs = locs if isinstance(locs, list) else []
    validate_locations(locs)
    return locs


def validate_locations(locs):
    """Structural validation of a facts-manifest location list. Returns True when valid."""
    if not isinstance(locs, list) or not locs:
        return False
    seen_ids = set()
    seen_stems = set()
    for loc in locs:
        if not isinstance(loc, dict):
            return False
        lid = loc.get("id")
        if not isinstance(lid, str) or not lid.strip():
            return False
        if lid in seen_ids:
            return False
        seen_ids.add(lid)
        if not isinstance(loc.get("name"), str) or not isinstance(loc.get("subnet"), str):
            return False
        sigs = loc.get("ssidSignatures")
        if not isinstance(sigs, list):
            return False
        if not all(isinstance(s, str) and s.strip() for s in sigs):
            return False
        rids = loc.get("routerIds")
        if not isinstance(rids, list):
            return False
        if not all(isinstance(r, str) and r.strip() for r in rids):
            return False
        data = loc.get("data")
        if not isinstance(data, dict):
            return False
        trip = (data.get("stateFile"), data.get("dbFile"), data.get("jsonl"))
        if not all(isinstance(t, str) and t.strip() for t in trip):
            return False
        if tuple(trip) in seen_stems:
            return False  # data stems must be unique per location
        seen_stems.add(tuple(trip))
    return True


def _ssid_matches(ssid, pattern):
    """Exact SSID match, or fnmatch-style wildcard (e.g. `TP-Link_*`). Case-insensitive."""
    return fnmatch.fnmatchcase(str(ssid).lower(), str(pattern).lower())


def detect_location(ssids, locations=None, manifest_path=None):
    """Return the id of the location whose ssidSignatures best match the on-air SSIDs.

    Counts how many `ssidSignatures` entries are present on-air; the highest count wins.
    Ties are broken by first manifest order; returns None when nothing matches.
    """
    locs = _as_location_list(locations, manifest_path)
    best_id, best_count = None, 0
    for loc in locs:  # manifest order → strict `>` keeps the first among ties
        sigs = [str(s) for s in (loc.get("ssidSignatures") or []) if str(s).strip()]
        count = 0
        for pattern in sigs:
            for ssid in (ssids or []):
                if ssid is None:
                    continue
                if _ssid_matches(ssid, pattern):
                    count += 1
                    break  # one signature counted once per scan, however many radios carry it
        if count > best_count:
            best_id, best_count = loc.get("id"), count
    if best_count <= 0:
        return None
    return best_id


def stems_for(loc, locations=None, manifest_path=None):
    """Resolve the per-location data stems {stateFile, dbFile, jsonl} (fallback: `unknown`)."""
    lid = None
    if isinstance(loc, dict):
        lid = loc.get("id")
    elif isinstance(loc, str):
        lid = loc
    locs = _as_location_list(locations, manifest_path)
    entry = next((l for l in locs if l.get("id") == lid), None) if lid else None
    data = entry.get("data") if entry else {}
    if not isinstance(data, dict):
        data = {}
    return {
        "stateFile": str(data.get("stateFile") or lid or UNKNOWN_STEM),
        "dbFile": str(data.get("dbFile") or lid or UNKNOWN_STEM),
        "jsonl": str(data.get("jsonl") or lid or UNKNOWN_STEM),
    }


def state_file_for(loc):
    """live_state_<stateFile>.json for the observed location (fallback: live_state_unknown.json)."""
    stem = stems_for(loc).get("stateFile") or UNKNOWN_STEM
    return os.path.join(HERE, "live_state_%s.json" % stem)


def db_file_for(loc):
    """signal_<dbFile>.sqlite for the observed location (fallback: signal_unknown.sqlite)."""
    stem = stems_for(loc).get("dbFile") or UNKNOWN_STEM
    return os.path.join(HERE, "signal_%s.sqlite" % stem)


def jsonl_file_for(loc):
    """signal_<jsonl>.jsonl for the observed location (fallback: signal_unknown.jsonl)."""
    stem = stems_for(loc).get("jsonl") or UNKNOWN_STEM
    return os.path.join(HERE, "signal_%s.jsonl" % stem)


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


def store_snapshot(con, data, loc=None):
    """Append each AP in the snapshot to the durable store for the observed location.

    Rows land via the connection handed in (already bound to the location's DB) and the
    JSONL line file is derived from the location's `data` stems. Returns row count.
    """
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
        with open(jsonl_file_for(loc), "a", encoding="utf-8") as f:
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


def storage_stats(con, loc=None):
    cur = con.execute("SELECT COUNT(*), COALESCE(MIN(ts),0), COALESCE(MAX(ts),0) FROM samples")
    n, oldest, newest = cur.fetchone()
    cur = con.execute("SELECT COUNT(*) FROM events WHERE kind = 'attenuated'")
    (ev,) = cur.fetchone()
    window = (newest - oldest) if newest > oldest else 0
    return {
        "file": os.path.basename(db_file_for(loc)),
        "samples": int(n),
        "events": int(ev),
        "oldest": oldest,
        "newest": newest,
        "window_sec": int(window),
    }


def main():
    cons = {}  # location stem -> sqlite connection (one durable store per location)
    dets = {}  # location stem -> Detector (per-location attenuation-streak state)
    # Optional manual override (same spirit as the page's manual location mode): set
    # SIGNAL_LOC to a location id from locations.json to pin routing; auto-detect otherwise.
    override = os.environ.get("SIGNAL_LOC") or None
    if override and not any(str(l.get("id")) == override for l in load_locations()):
        print("SIGNAL_LOC=%r is not a known location id; ignoring" % override, flush=True)
        override = None
    loc = None
    print("listen_store: listening + storing →", db_file_for(loc), flush=True)
    while True:
        data = read_scan()
        if data:
            aps = data.get("aps", [])
            loc = override if override else detect_location([a.get("ssid") for a in aps])
            data["loc"] = loc
            # persist the enriched on-air snapshot (same shape + the new `loc` field)
            with open(SCAN_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f)
            stem = loc or UNKNOWN_STEM
            con = cons.get(stem)
            if con is None:
                con = sqlite3.connect(db_file_for(loc))
                cons[stem] = con
            init_db(con)
            det = dets.get(stem)
            if det is None:
                det = Detector()
                dets[stem] = det
            store_snapshot(con, data, loc)
            paths = det.evaluate(con, aps)
            state = {
                "ts": time.time(),
                "generated": fmt_ts(time.time()),
                "store": storage_stats(con, loc),
                "paths": paths,
            }
            with open(state_file_for(loc), "w", encoding="utf-8") as f:
                json.dump(state, f)
            flagged = ["%s (ch %s)" % (p["ssid"], p["ch"]) for p in paths if p["attenuated"]]
            if flagged:
                print("  [%s] attenuating: %s" % (state["generated"], ", ".join(flagged)), flush=True)
        time.sleep(LOOP_SEC)


if __name__ == "__main__":
    main()
