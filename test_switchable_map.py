"""Backend tests for the switchable signal map — Tasks 1-4 (facts manifest, detection, routing, discovery)."""

import json
import re
import sqlite3
from pathlib import Path

import listen_store

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "locations.json"
PAGE_PATH = HERE / "wifi_map_live.html"

OFFICE_SSIDS = [
    "SKUNKNET",
    "Tenda_8F4DB8",
    "GlobeAtHome_AE826_2.4",
    "DIRECT-5248F729",
    "Tenda2",
    "CityHall-Queue",
    "GFiber_8B104",
]
CAMPELLA_SSIDS = ["ParaFiber", "WirelessNet", "TP-Link_1AE8_5G"]

PAGE_ROUTER_ID_RE = re.compile(r"""\bid\s*[:=]\s*['"]([A-Z]{2})['"]""")


def _locs():
    return listen_store.load_locations(str(MANIFEST_PATH))


def _snapshot(aps, ts=1795354000.0):
    return {"ts": ts, "aps": [dict(a) for a in aps]}


def _aps_for(ssids):
    out = []
    for i, s in enumerate(ssids):
        out.append({"ssid": s, "ch": 36 + 13 * i, "rssi": -50 - i, "dist": 1.5 + i})
    return out


def _sample_count(con):
    return int(con.execute("SELECT COUNT(*) FROM samples").fetchone()[0])


# ---------------------------------------------------------------- Task 1 — facts manifest

def test_locations_json_parses_and_has_exactly_two_entries():
    doc = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    locs = doc.get("locations")
    assert isinstance(locs, list)
    assert len(locs) == 2


def test_camella_manifest_entry_verbatim():
    loc = next(l for l in _locs() if l["id"] == "camella")
    assert loc["name"] == "Camella"
    assert loc["subnet"] == "192.168.1.0/24"
    assert loc["ssidSignatures"] == ["ParaFiber", "WirelessNet", "TP-Link_*"]
    assert loc["routerIds"] == ["PF", "WN", "TP"]
    assert loc["data"] == {"stateFile": "camella", "dbFile": "camella", "jsonl": "camella"}


def test_office_manifest_entry_verbatim():
    loc = next(l for l in _locs() if l["id"] == "office")
    assert loc["name"] == "The office"
    assert loc["subnet"] == "192.168.100.0/24"
    assert loc["ssidSignatures"] == [
        "SKUNKNET", "Tenda_8F4DB8", "GlobeAtHome_AE826_2.4",
        "DIRECT-5248F729", "Tenda2", "CityHall-Queue", "GFiber_8B104",
    ]
    assert loc["routerIds"] == ["SK", "TE", "GH", "CH", "GF"]
    assert loc["data"] == {"stateFile": "office", "dbFile": "office", "jsonl": "office"}


def test_each_location_has_unique_data_stems():
    locs = _locs()
    stems = [tuple(l["data"][k] for k in ("stateFile", "dbFile", "jsonl")) for l in locs]
    assert len(set(stems)) == len(stems)  # each location owns a unique stem set
    for l in locs:
        assert set(l["data"].keys()) == {"stateFile", "dbFile", "jsonl"}


def test_manifest_loads_and_validates():
    locs = _locs()
    assert isinstance(locs, list) and len(locs) == 2
    assert listen_store.validate_locations(locs) is True
    assert listen_store.validate_locations([]) is False
    assert listen_store.validate_locations([{"id": "x"}]) is False


def _page_router_ids():
    return set(re.findall(PAGE_ROUTER_ID_RE, PAGE_PATH.read_text(encoding="utf-8")))


def test_router_id_contract_page_vs_manifest():
    ids = _page_router_ids()
    assert ids, "expected router id literals in wifi_map_live.html"
    known = {rid for loc in _locs() for rid in loc["routerIds"]}
    assert ids <= known, "page invents router ids absent from the facts manifest: %s" % sorted(ids - known)
    for rid in sorted(ids):
        owners = [loc["id"] for loc in _locs() if rid in loc["routerIds"]]
        assert len(owners) == 1, "router %s must map to exactly one location, got %s" % (rid, owners)


# ---------------------------------------------------------------- Task 2 — detect_location + "loc" in snapshot

def test_detect_location_office_normal_ssids():
    assert listen_store.detect_location(OFFICE_SSIDS) == "office"


def test_detect_location_camella_normal_ssids():
    assert listen_store.detect_location(CAMPELLA_SSIDS) == "camella"


def test_detect_location_unknown_ssids():
    assert listen_store.detect_location(["ZTE_2.4G_XXu9Eh", "Fukz", "<hidden>"]) is None


def test_detect_location_highest_count_wins():
    assert listen_store.detect_location(["SKUNKNET", "Tenda_8F4DB8", "GFiber_8B104"]) == "office"
    assert listen_store.detect_location(["ParaFiber", "WirelessNet"]) == "camella"


def test_detect_location_ambiguous_tie_break_first_manifest_order():
    # one office + one camella signature on air → both count 1 → tie → first in manifest order
    assert listen_store.detect_location(["SKUNKNET", "ParaFiber"]) == "camella"


def test_live_data_snapshot_round_trip_loc(tmp_path, monkeypatch):
    monkeypatch.setattr(listen_store, "SCAN_FILE", str(tmp_path / "live_data.json"))
    snap = {
        "ts": 1795353982.0,
        "aps": [{"ssid": "SKUNKNET", "ch": 40, "rssi": -52, "dist": 2.2}],
        "loc": "office",
    }
    (tmp_path / "live_data.json").write_text(json.dumps(snap), encoding="utf-8")
    data = listen_store.read_scan()
    assert data is not None
    assert data["loc"] == "office"
    assert data["aps"][0]["ssid"] == "SKUNKNET"


# ---------------------------------------------------------------- Task 3 — per-location persistence + routing

def test_loc_derives_per_location_file_stems(tmp_path, monkeypatch):
    monkeypatch.setattr(listen_store, "HERE", str(tmp_path))
    assert listen_store.state_file_for("office") == str(tmp_path / "live_state_office.json")
    assert listen_store.db_file_for("office") == str(tmp_path / "signal_office.sqlite")
    assert listen_store.jsonl_file_for("office") == str(tmp_path / "signal_office.jsonl")
    assert listen_store.state_file_for("camella") == str(tmp_path / "live_state_camella.json")
    assert listen_store.db_file_for("camella") == str(tmp_path / "signal_camella.sqlite")
    assert listen_store.jsonl_file_for("camella") == str(tmp_path / "signal_camella.jsonl")
    # location-less fallback (loc == null) — never the legacy files
    assert listen_store.state_file_for(None) == str(tmp_path / "live_state_unknown.json")
    assert listen_store.db_file_for(None) == str(tmp_path / "signal_unknown.sqlite")
    assert listen_store.jsonl_file_for(None) == str(tmp_path / "signal_unknown.jsonl")


def _run_listener_cycle(tmp_path, monkeypatch, ssids):
    monkeypatch.setattr(listen_store, "HERE", str(tmp_path))
    monkeypatch.setattr(listen_store, "SCAN_FILE", str(tmp_path / "live_data.json"))
    scan = tmp_path / "live_data.json"
    scan.write_text(json.dumps(_snapshot(_aps_for(ssids))), encoding="utf-8")
    data = listen_store.read_scan()
    loc = listen_store.detect_location([a.get("ssid") for a in (data or {}).get("aps") or []])
    data["loc"] = loc
    con = sqlite3.connect(listen_store.db_file_for(loc))
    listen_store.init_db(con)
    n_rows = listen_store.store_snapshot(con, data, loc)
    state = {
        "ts": 1795354000.0,
        "generated": "12:00:00",
        "store": listen_store.storage_stats(con, loc),
        "paths": [],
    }
    with open(listen_store.state_file_for(loc), "w", encoding="utf-8") as f:
        json.dump(state, f)
    con.close()
    return data, loc, n_rows, state


def test_full_listener_cycle_per_location(tmp_path, monkeypatch):
    for ssids, expect in ((OFFICE_SSIDS, "office"), (CAMPELLA_SSIDS, "camella")):
        data, loc, n_rows, state = _run_listener_cycle(tmp_path, monkeypatch, ssids)
        assert loc == expect
        assert data["loc"] == expect
        assert n_rows > 0
        assert listen_store.state_file_for(loc) == str(tmp_path / ("live_state_%s.json" % loc))
        assert listen_store.db_file_for(loc) == str(tmp_path / ("signal_%s.sqlite" % loc))
        assert listen_store.jsonl_file_for(loc) == str(tmp_path / ("signal_%s.jsonl" % loc))
        state_file = tmp_path / ("live_state_%s.json" % loc)
        assert state_file.exists()
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert saved["store"]["file"] == ("signal_%s.sqlite" % loc)


def test_camella_history_untouched_when_office_detected(tmp_path, monkeypatch):
    monkeypatch.setattr(listen_store, "HERE", str(tmp_path))
    con_c = sqlite3.connect(str(tmp_path / "signal_camella.sqlite"))
    listen_store.init_db(con_c)
    listen_store.store_snapshot(con_c, _snapshot(_aps_for(CAMPELLA_SSIDS)), "camella")
    n_before = _sample_count(con_c)
    con_c.close()

    con_o = sqlite3.connect(str(tmp_path / "signal_office.sqlite"))
    listen_store.init_db(con_o)
    n_o = listen_store.store_snapshot(con_o, _snapshot(_aps_for(OFFICE_SSIDS)), "office")
    con_o.close()

    con_c2 = sqlite3.connect(str(tmp_path / "signal_camella.sqlite"))
    assert _sample_count(con_c2) == n_before
    con_c2.close()
    assert n_o > 0
    # legacy names must never be (re)created by routed writes
    assert not (tmp_path / "signal_history.sqlite").exists()
    assert not (tmp_path / "signal_history.jsonl").exists()


def test_camella_cycle_writes_live_state_camella_and_not_legacy(tmp_path, monkeypatch):
    data, loc, n_rows, state = _run_listener_cycle(tmp_path, monkeypatch, CAMPELLA_SSIDS)
    assert loc == "camella"
    assert n_rows > 0
    assert (tmp_path / "live_state_camella.json").exists()
    assert not (tmp_path / "live_state.json").exists()
    assert (tmp_path / "signal_camella.jsonl").exists()
    assert not (tmp_path / "signal_history.jsonl").exists()


# ---------------------------------------------------------------- Task 4 — locations.json exposed for the page

def test_locations_json_exposed_for_page():
    assert MANIFEST_PATH.is_file()
    doc = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert len(doc.get("locations", [])) == 2
