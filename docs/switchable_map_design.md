# Design — Multi-Location Switchable Signal Map

## Goal
Turn the location-specific Signal Map into a **single switchable page** supporting ≥2
locations (Camella and "The office") so you can move between places without breaking
either one, and so each location's data + history stays honest and *separate*.

Chosen scope (from you): same Mac, one switchable page, keep Camella intact
("might return"). Design direction unchanged: dark glowing HUD, thin luminous cyan
lines, Space Grotesk + Space Mono, status-green live accents, `prefers-reduced-motion`
honored.

## Verified facts
- Same Mac is the "You" sensor; physically at ONE place at a time.
- `livescan.swift` is **location-agnostic** — emits whatever networks are on the air now.
- The page config (router bearings, devices, persons, unknown objects, LAN table,
  honesty text, header label) is **entirely per-location**.
- Office on-air right now (verified by a real scan):
  | SSID | ch | RSSI | est. dist | role |
  |---|---|---|---|---|
  | Tenda_8F4DB8 | 2 (2.4G) | −34 | 0.7 m | AP (not yours) |
  | **SKUNKNET** | 40 (5G) | −52 | 2.2 m | **YOUR access point** |
  | GlobeAtHome_AE826_2.4 | 9 / 48 | −59 / −76 | 3.5 / 10.7 m | AP |
  | DIRECT-5248F729 | 6 | −67 | 5.9 m | AP |
  | Tenda2 | 4 | −77 | 11.4 m | AP |
  | CityHall-Queue | 1 | −80 | 13.9 m | AP |
  | GFiber_8B104 | 56 | −87 | 22 m | AP |

## Honesty constraint (the line we will NOT cross)
At the office I only have **distances**, not measured directions. So office router
**bearings** and office **unknown objects** are **assumed** layout, rendered with the
same dashed / "assumed" treatment already used today — a candidate, never a verdict.
Only "You" is a real, measured x,y at the office. SKUNKNET is the "your access point"
anchor. Distance is live from RSSI; direction is assumed until we walk-calibrate.

## Design

### 1. Single page, `LOCATIONS` registry
Refactor `wifi_map_live.html` into a switchable page. The page holds a `LOCATIONS`
array. Each entry is the **presentation** config for one place:
```
{ id, name, subnet, routers[], devices[], persons[], obstacles[], lanTable[],
  honestyHtml }
```
- `camella` → the current Camella config, copied verbatim (already backed up at
  `wifi_map_live.original.html`). Nothing about Camella changes.
- `office`   → new config. `persons` = You (measured, center) only. `obstacles` =
  several "Unknown object 1–N" placed by assumed bearing+dist. `routers` = the
  office APs above; SKUNKNET is the `your AP` anchor, others get **assumed** bearings
  spread around. `lanTable` = best-effort (populated during implementation from a
  quick on-subnet probe; if none resolves, show the observed APs with an honest note).

### 2. Location selection
- A **location selector** in the header (Office ↔ Camella). 
- **Auto-detect** on load: the page reads the live scan and, if the on-air SSIDs match
  a known location, selects it and shows a "you're at: <location>" hint.
- **Manual override is honoured** and persisted to `localStorage('active-location')` so
  a manual choice is never silently overwritten while you review another place.
- The "You" measured node, pan/zoom, and direct object-dragging all keep working;
  object positions persist **per location id** (`obstacle-positions-<locId>`), so
  Camella's object layout is not polluted by the office's.

### 3. Data routing (facts vs presentation split)
Separate **facts** from **presentation** to avoid drift:
- New `locations.json` — the single source of truth for **facts only**:
  `{ id, name, subnet, ssidSignatures:[…], data:{ stateFile, dbFile, jsonl } }`.
  The **listener** reads this to know which SSIDs belong to which place.
- The **page** fetches `locations.json` for the selector list + data-file names, but
  embeds its own **visual** config (bearings, persons, objects, LAN table, honesty).
- **Object positions** stay in `localStorage`, scoped per location id.

### 4. Backend per-location isolation
`listen_store.py` gains location awareness. Because the Mac is only at one place at a
time, only one location's SSIDs will be on the air. The listener:
1. Detects the active location by matching the scan's SSIDs against `locations.json`.
2. Routes the scan to that location's own files:
   `live_state_<id>.json`, `signal_<id>.sqlite`, `signal_<id>.jsonl`.
This keeps Camella's baselines/history fully independent from the office's, so returning
to Camella preserves its real attenuation record — and the office starts its own clean
history. The transient `live_data.json` stays a single instantaneous on-air snapshot
(the rail always shows what's currently around you, regardless of which place you're
viewing).

## Files touched
- `wifi_map_live.html` — refactor to switchable (py `LOCATIONS`, selector, per-loc data
  polling, per-loc localStorage, auto-detect + override).
- `locations.json` — new shared facts manifest (listener + page read it).
- `listen_store.py` — add location detection + per-location DB/state/jsonl output.
- `livescan.swift` — **unchanged** (already generic).
- Camella config preserved as `camella`; `wifi_map_live.original.html` kept as backup.

## Verification (done before we call it done)
- Serve and open the page; switch Office ↔ Camella; confirm each renders its own config,
  polls `live_state_<id>.json`, and uses its own `obstacle-positions-<id>`.
- Office map shows SKUNKNET as your AP at ~2.2 m with an assumed bearing; objects
  draggable; pan/zoom; honesty note reads as "assumed".
- Restart `livescan.swift` loop + `listen_store.py`; confirm `listen_store` routes to the
  office files while at the office; no console errors; no horizontal overflow.
- Confirm Camella map still fully works and its data is no longer being polluted.

## Out of scope (future, noted not built now)
- Walking triangulation at the office to replace assumed bearings (could later make
  routers draggable for calibration).
- Forcing `using-superpowers` instructions (unrelated; separate item).
