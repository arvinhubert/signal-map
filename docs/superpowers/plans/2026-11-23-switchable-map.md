# Multi-Location Switchable Signal Map Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Refactor the single-location Signal Map into one switchable page supporting "Camella" (preserved) and "The office" (new), routing each location's live data + history into its own files while preserving the HUD design and the honesty rules.

**Architecture:** Keep `livescan.swift` untouched (location-agnostic). Introduce a single shared facts manifest `locations.json` (which SSIDs belong to which place, per-location data filenames, per-location router ids). Refactor `listen_store.py` to detect the active location from the on-air scan and route to per-location `live_state_<loc>.json` + `signal_<loc>.sqlite` + `signal_<loc>.jsonl`, so Camella's history stays intact. Refactor `wifi_map_live.html` into a `LOCATIONS` registry with a selector: the page auto-detects location by on-air SSIDs, honors a persisted manual override, and fits each place's own presentation config (routers/persons/objects/LAN/honesty) with router *directions* and *objects* marked **assumed** (distances are live; only "You" is measured).

**Tech Stack:** Swift (unchanged) · Python 3 + stdlib (sqlite3/json/statistics) + pytest 9.0.3 (dev) · single-page HTML/JS (Canvas 2D, fetch, localStorage) · served by `python3 -m http.server 8899`.

**Spec:** `docs/switchable_map_design.md`

## Global Constraints
- No new runtime deps (Python stdlib only). pytest is dev-only. `livescan.swift` is not modified.
- Router IDs are the cross-file contract and MUST match exactly: office `SK,TE,GH,CH,GF`; camella `PF,WN,TP`. The same id appears in `locations.json` `routerIds` and in the page's `LOCATIONS.<loc>.routers[].id`. Never invent ids.
- Copy rules: office's "your access point" node is **SKUNKNET** (NOT the closest Tenda). Office router directions and unknown objects are ASKED/treated as *assumed* (dashed borders/"an"); only "You" gets a real measured x,y. Camella keeps its measured-fixed bearings.
- Honesty line is parameterized per location (Camella wording unchanged; office says distances only, directions assumed, candidates not verdicts).
- Path-loss model unchanged: `d = 10^((−40 − rssi) / (10·3.5))`, ref −40 dBm @1m, n=3.5. Never hardcode measured distances; always derive from live RSSI.
- `prefers-reduced-motion` honored; thin luminous cyan lines + Space Grotesk/Space Mono + status-green live accents preserved.
- Per-location persistence keys namespaced by location id: `obstacle-positions-<locId>` and `active-location` (manual override).

## Task Structure

### Task 1 — Backend: `locations.json` facts manifest
- [ ] 1.1 Create `locations.json` with schema (per spec §3):
      `{ "locations": [ { "id", "name", "subnet", "ssidSignatures": ["exact SSID strings"], "routerIds": ["SK","TE",...], "data": { "stateFile": "<id>", "dbFile": "<id>", "jsonl": "<id>" } } ] }`.
- [ ] 1.2 Fill Camella entry verbatim: id `camella`, name `Camella`, subnet `192.168.1.0/24`, ssidSignatures `ParaFiber`,`WirelessNet`,`TP-Link_*`, routerIds `PF,WN,TP`, data stems `camella`.
- [ ] 1.3 Fill Office entry: id `office`, name `The office`, subnet `192.168.0.0/24`, ssidSignatures exact on-air SSIDs `SKUNKNET`,`Tenda_8F4DB8`,`GlobeAtHome_AE826_2.4`,`DIRECT-5248F729`,`Tenda2`,`CityHall-Queue`,`GFiber_8B104`, routerIds `SK,TE,GH,CH,GF`, data stems `office`.
- [ ] 1.4 Add a `locations.validate()`/`load_locations()` helper + a pytest test asserting every `routerIds` id appears in the page's `LOCATIONS` and vice-versa (basic contract test), plus a test that each location id has unique data stems.

### Task 2 — Backend: return `"loc"` in `listener` output
- [ ] 2.1 `listen_store.py`: add location detection function `detect_location(ssids, manifest)` → returns location id or `null`. Matching rule: count how many `ssidSignatures` entries are present on-air; highest count wins; ties broken by first manifest order; `null` if none match.
- [ ] 2.2 `listen_store.py`: when writing the on-air snapshot (the current `live_data.json` shape), include `"loc": "<locId>|null"` in the top-level output so the page + tests can see classification without re-reading `locations.json`.
- [ ] 2.3 Add pytest: normal office SSIDs → `office`; normal camella SSIDs → `camella`; unknown SSIDs → `null`; ambiguous where both appear → tie-break rule; and a unit test on `live_data.json` round-trip containing a valid `loc` field.

### Task 3 — Backend: per-location persistence + routing
- [ ] 3.1 Refactor the state/history writer so the *observed* location routes to `live_state_<loc>.json`, `signal_<loc>.sqlite`, `signal_<loc>.jsonl` derived from `data` stems (`stateFile`/`dbFile`/`jsonl`). When `loc` is `null`, keep writing to a `live_state_unknown.json` fallback (or the current default file) without corrupting existing files.
- [ ] 3.2 Preserve Camella's existing history: detection must NOT rewrite `signal_history.sqlite`/`signal_history.jsonl`. Rule (decided): canonicalize to the new `<loc>` stems — Camella history henceforth writes to `signal_camella.sqlite`/`signal_camella.jsonl`/`live_state_camella.json` and the old `signal_history.*`/`live_state.json` files are left on disk untouched (superseded, never deleted). Add a test that after detection=office, `signal_camella.sqlite` row count is unchanged and a new `signal_office.sqlite` receives rows.
- [ ] 3.3 The Camella legacy `live_state.json` (old file) is superseded by `live_state_camella.json`. Do not delete the old file; document the new name in the page read paths. Add test: running the listener with camella SSIDs writes `live_state_camella.json` (and NOT overwrite `live_state.json`).
- [ ] 3.4 Add a pytest that simulates a full listener cycle per location and asserts files landed in the correct per-location outputs and `loc` field is correct.

### Task 4 — Backend: expose per-location discovery to the page
- [ ] 4.1 Ensure the page has a single, stable way to learn the location list + per-location data filenames. Decision: expose `locations.json` verbatim at a canonical path the server already serves, and have the page `fetch('locations.json')` at startup (same for `live_data.json`). Keep the manifest OUT of the page (page has only VISUAL config; facts from manifest). Add a pytest that `locations.json` parses and contains exactly 2 entries.

### Task 5 — Frontend: `LOCATIONS` registry + selector + auto-detect
- [ ] 5.1 In `wifi_map_live.html`, add a `LOCATIONS` object keyed by id containing ONLY visual/presentation config for each place: name, routers (with bearings/assumed flags), persons, devices, obstacles (initial shapes), LAN table, honesty line, and a pointer to that location's `data` file stems (imported from the manifest at runtime, not duplicated string literals).
- [ ] 5.2 Add a location selector UI (a small HUD drop-down or toggle). Changing it calls `setLocation(id)`.
- [ ] 5.3 `setLocation(id)`:
      - persists manual choice to `localStorage['active-location']`;
      - switches all visual config + polling source to `live_state_<stem>.json`;
      - resets/reloads persons, routers, obstacles from that location's config;
      - per-location object positions loaded from `localStorage['obstacle-positions-<id>']`;
      - updates page title/honesty/`#subnet`/LAN table.
- [ ] 5.4 On load: `fetch('locations.json')` → build runtime file-stem map → attempt auto-detect from on-air `live_data.json` (read its `loc` field) → if manual override exists in `localStorage['active-location']`, prefer it; otherwise use detected; otherwise default to `camella`. Show a subtle "auto | manual" indicator.
- [ ] 5.5 Auto-detect must be idempotent: the selector never fights a manual override; manual override only cleared by an explicit "auto" reset control.

### Task 6 — Frontend: office config (assumed directions & objects)
- [ ] 6.1 Populate the office entry in `LOCATIONS` with routers matching the manifest ids: `SK`(SKUNKNET, "your access point"), `TE`(Tenda_8F4DB8), `GH`(GlobeAtHome_AE826_2.4), `CH`(CityHall-Queue), `GF`(GFiber_8B104). All office router bearings are `assumed:true` (dashed direction ticks, orientation unknown). The only real point is "You".
- [ ] 6.2 Office persons = `You` only. Devices (unmeasured) optional; mark unmeasured nodes as assumed.
- [ ] 6.3 Office obstacles: no real angles → use an assumed initial layout (e.g. desk/partition/wall) with `assumed:true` so they render dashed until the user repositions via `saveObstacles()` (which persists to `obstacle-positions-office`).
- [ ] 6.4 Office honesty line: "Distances from live RSSI; directions and objects assumed. 'You' is the only measured point. A candidate is not a verdict."
- [ ] 6.5 Verify contract: none of the office router `id`s are invented; each matches a key in the office `LOCATIONS` entry.

### Task 7 — Frontend: assumed rendering + honesty in the drawing layer
- [ ] 7.1 Route drawing: for assumed routers draw distance circles as before but direction ticks/marker as *dashed/ghost*; for measured (Camella) keep solid. Rooms/labels unchanged.
- [ ] 7.2 Obstacle drawing respects its `assumed` flag (dashed fill/stroke vs solid). `drawObstacle(o,likely)` gains an assumed branch using the existing dashed style.
- [ ] 7.3 The honesty `#free`/status line renders the current location's honesty text and toggles live/assumed styling (status-green only when live data present; otherwise neutral). Respect `prefers-reduced-motion` for any new animation.
- [ ] 7.4 Add a focused code review checklist item: confirm only "You" gets a real x,y; distances computed from live RSSI; no hardcoded position for non-You nodes in office.

### Task 8 — Verify end-to-end
- [ ] 8.1 Run `pytest` and confirm all new + existing tests green.
- [ ] 8.2 Serve the dir; open `wifi_map_live.html`; confirm it loads, fetches `locations.json` + `live_data.json`, and the selector lists both places.
- [ ] 8.3 With current office on-air scan active, confirm auto-detect lands on "The office," polling `live_state_office.json`, router directions dashed, only "You" sits at a real point, honesty line correct.
- [ ] 8.4 Manually switch to Camella; confirm it reads `live_state_camella.json`, keeps old bearings solid, and Camella history (`signal_camella.sqlite`) is not touched.
- [ ] 8.5 Reload the page and confirm the manual override persists; use the reset control to return to auto.
- [ ] 8.6 Restart the live pipeline (`livescan.swift` loop + `listen_store.py`) and confirm new office snapshots route to office files while everything renders without console errors.

## Review Focus
- Cross-file contract: do router ids match exactly between `locations.json` and the page `LOCATIONS`? Is the office AP really SKUNKNET?
- Honesty: is office shown as "assumed" (dashes/an), never a verdict? Is only "You" measured?
- Separation: do Camella's history + config stay byte-for-byte intact (no destructive migration)?
- No runtime deps added; `livescan.swift` untouched.
- Polling source + file stems all derive from `locations.json`, never duplicated string literals in the page.

## Proportion
Small, medium, and large steps are balanced. Tasks 1–4 (backend) are small-to-medium and tightly coupled to the file contract — do them first and verify together. Tasks 5–7 (frontend) are medium and depend on the manifest. Task 8 is verification. Recommend single-threaded native execution (subagent-driven) execution for Tasks 1–4 as one coupled unit, then Tasks 5–7 as another, then Task 8; the coupling is high, so subagent-driven-development is recommended.
