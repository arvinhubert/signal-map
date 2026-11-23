# Wi-Fi Presence & Human Positioning — Research Document

**Question:** Can a device connected to the router (e.g., a Raspberry Pi) map presence in a room, and what are the best alternatives for Wi-Fi "sensing" / CSI presence detection?

**Scope:** Research only — no code changed. This documents what is real today (2026), what is hype, and what the cheapest honest path is for the existing `livescan.swift` → `wifi_map_live.html` project.

**Bottom line up front:** Yes, a device that merely *associates* with the router gives you at most a coarse "is anything human near the room" — but it is genuinely **presence/motion detection, not 2-D positioning.** To get real per-person location you need either (a) multiple sniffing nodes (2–3 Pis/ESP32s) doing trilateration, or (b) router-side CSI. This document separates "presence/motion" from "localization" because the media conflates them, and the honest answer depends entirely on which one you actually want.

---

## 1. Core concept: what CSI / Wi-Fi sensing actually gives you

### 1.1 What CSI is

**Channel State Information (CSI)** is the measured state of the wireless channel. It is **not** a single number like RSSI — it is a **vector of complex values per subcarrier**, each with an **amplitude and a phase**, describing how the 2.4/5/6 GHz signal was scattered, reflected, absorbed, and faded between the transmitter and receiver. (Source: [Wikipedia — Channel state information](https://en.wikipedia.org/wiki/Channel_state_information).)

```
RSSI:  one scalar  → "-62 dBm"
CSI:   vector      → [ {subcarrier 1: amp 0.9, phase 110°}, ... {subcarrier 64: ...} ]  per packet
```

The reason CSI matters for sensing: **furniture, walls, and people all change the multipath environment.** A person walking into a room shifts the phase and amplitude on many subcarriers simultaneously in a *fingerprintable*, *repeatable* way. RSSI only captures the gross power loss — it is heavily biased by distance and fades, so it is nearly useless for detecting a *stationary* person.

### 1.2 What the standard actually promises

IEEE **802.11bf** (Wi-Fi Sensing) formalizes this. The standard was approved/project-started in **September 2020** and defines sensing applications in four domains (from [Wikipedia — IEEE 802.11bf](https://en.wikipedia.org/wiki/IEEE_802.11bf)):

| Domain | Meaning | Example |
|---|---|---|
| **Detection** | Is anything there / did something happen? | motion, presence, intrusion |
| **Localization** | *Where* is it? | x,y (and z) position |
| **Recognition** | *What / who* is it? | gesture, human/animal/vehicle, identity |
| **Estimation** | *What state*? | breathing rate, heartbeat, gait, sleep |

Sensing works by using **OFDM-based RSSI + phase (i.e., CSI)** and can reuse data already exchanged for communication — no extra transmitter needed on the device side. Encrypted traffic is fine because sensing only uses the channel statistics, not the payload.

### 1.3 The honest distinction you must keep in mind

The widely shared videos and headlines ("your Wi-Fi router knows when you enter a room") describe **Detection (motion/presence)** — and *that* claim is essentially true. What media often implies, but does **not** deliver, is **Localization** (precise x,y). Do not let a presence-detection demo be sold to you as a positioning system.

> **Rule of thumb:** A single CSI/motion sensor = **presence/motion**. Two or more cooperating sensors (or router-side multi-antenna CSI) = **approximate localization**. There is no single-antenna device that gives you trustworthy x,y from one point.

---

## 2. Direct answer: does a device "associating" to the router map presence?

**Short answer: Only weakly, and only for "is a device here," not "is a person present."**

### 2.1 What association gives you

When your Pi (or Mac, or phone) associates with the router, the router (and the client) know:

- A host exists (MAC/pairing), and
- Its **RSSI** to the access point.

That is it. From a *single* AP you can convert RSSI to a distance via a path-loss model — which is exactly what `livescan.swift` already does:

```
d = 10^((−40 − rssi) / (10 · 3.5))
```

But this distance is a **ring around one AP**, not a point. It tells you "about 4 meters from the router," which could be the doorway, the desk, or the far wall. With **one** AP you cannot tell *which*. This is an inherently **under-determined** problem: 1 anchor → distance ring; 2 anchors → 2 circle intersection (2 candidate points); 3 anchors → unique point (trilateration).

### 2.2 The two big caveats

1. **"A device is associated" ≠ "a person is present."** Your phone in the bag, the TV, the Pi itself, and a smart bulb are all "present" and none is a human. Presence from association is really **device** presence, not **person** presence.
2. **RSSI is noisy.** Foliage, people, doors, and multipath move the reading by ±5 dB easily, which at N=3.5 is ±~1.5 m of jitter. Good enough for "roughly near the router," nowhere near for "on the couch vs. at the desk."

### 2.3 What your current project actually does

Your `wifi_map_live.html` + `livescan.swift` already do the **single-anchor device** version of this:

- The Mac scans (CoreWLAN, no sudo needed), gets RSSI per AP.
- It positions the **routers/signal sources** (PF/WN/TP) on the Canvas via the path-loss ring — so the *Mac is the center* and the routers are placed around it.
- Persons ("Maryl", "Phone") are **pinned as "associated"** near their serving AP. They are *assumed*, not *measured*.

The only thing actually being localized in the live map is **the Mac**, and even that is a distance *ring*, not a true fix.

> **Conclusion for this section:** Association gives you **device presence + rough distance to one AP**. It does **not** give human presence, and it does **not** give 2-D position. Every star below is about upgrading exactly these two gaps.

---

## 3. Raspberry Pi monitor-mode approach (you own the Pi; sudo is free)

This is the natural first upgrade because **on your own Pi, sudo is not blocked** (unlike the unprivileged Mac where `tcpdump`/`wdutil`/monitor mode are off-limits). A Pi can do things the Mac cannot.

### 3.1 What a Pi can do that the Mac cannot

| Capability | Mac (CoreWLAN, no sudo) | Pi (sudo free) |
|---|---|---|
| Scan for APs (RSSI per router) | ✔ yes | ✔ yes |
| **Promiscuous / monitor mode** (hear *all* traffic, not just your own) | ✖ blocked | ✔ yes |
| **Sniff probe requests** (phones/tablets that are *not* associated, broadcasting) | ✖ blocked | ✔ yes |
| Run `tcpdump`, `airodump-ng`, Python CSI libs | ✖ restricted | ✔ yes |

### 3.2 The honest limits of a *single* Pi in monitor mode

A Pi in monitor mode can capture:

- **Probe requests** from unassociated devices (phones scanning for networks) — this is "who is broadcasting nearby," not "who is home."
- **Data traffic RSSI** from associated clients.
- **(On supported chips) CSI.** See the PiSense work below.

But a **single** Pi is still **one anchor**. It gives you the same distance-ring limitation as the router — unless you use CSI *features* (phase/multipath) rather than just RSSI, in which case you can detect **motion** (a person moving changes the CSI signature) even with one node. Presence-while-still is much harder.

### 3.3 Real, documented Pi implementations

- **PiSense** — a Raspberry Pi **4B** occupancy-detection framework using **CSI extracted from commodity Wi-Fi**, published 2026 (Source: [link.springer.com/article/10.1007/s00607-026-01751-9](https://link.springer.com/article/10.1007/s00607-026-01751-9)). This is the *right* reference: Pi 4B (the exact hardware you likely own), CSI-based, real occupancy detection. It is a research system — expect to read code and tune it, not `pip install`.
- **"Wi-Fi Sensing via Raspberry Pi" (Hackster.io)** — uses the **on-board Wi-Fi** of a Pi to detect motion *through walls* using Wi-Fi RF (Source: [hackster.io/mzakharo/wifi-sensing-via-raspberry-pi-ff1087](https://www.hackster.io/mzakharo/wifi-sensing-via-raspberry-pi-ff1087)). Demonstrates the single-node **motion** case clearly.
- **Probe-request monitors** — `k-worker/rpi-wifi-probe-monitor` (headless probe capture) and `FanchenBao/probe_request_monitor_RPi3Bplus` (Source: [github.com/FanchenBao/probe_request_monitor_RPi3Bplus](https://github.com/FanchenBao/probe_request_monitor_RPi3Bplus)). Note the critical detail: **on older Pi models the Wi-Fi chip is firmware-locked and needs a `nexmon` patch** to enable monitor mode. The RPi 3B+ (BCM43455) famously requires this. **Pi 4B** uses the same-class Broadcom part and has the same caveat; **Pi 5** uses a different chip (and has no Wi-Fi on some SKUs — check). Always verify monitor-mode support for your exact model + OS before assuming it "just works."

### 3.4 The realistic conclusion for the Pi

- **Single Pi, CSI, one room:** detect **motion / presence** (with effort). Good. Works through walls. No human identity.
- **Single Pi, RSSI-only:** barely better than the router. Don't bother beyond what you have.
- **2–3 Pis (or Pis + ESP32s) in different corners:** now you can **trilaterate** and get approximate **x,y per associated device**. This is the realistic path to actual **2-D localization**.

---

## 4. Alternatives, compared honestly (with cost)

### 4.1 ESP32 CSI — best effort-per-dollar

From [esp-csi (espressif)](https://github.com/espressif/esp-csi): **all** ESP32 series (ESP32, S2, C3, S3, C5, C6, C61) support CSI. Returns not just RSSI but RF noise floor, reception time, and per-packet antenna/`rx_ctrl`. It can work in multiple modes:

- **Get router CSI:** one ESP32 pings the router and reads CSI from the ping reply — *no firmware change on the router needed*; this is the mode relevant to your locked-down home router.
- **CSI between two ESP32s:** controlled, highest-fidelity setup for a room you instrument.
- **Broadcast CSI:** highest accuracy but needs an extra packet-sender node.

Also: these ESP32s natively do **BLE**, which lets you combine Wi-Fi sensing with BLE beacon/proximity — you are not stuck with Wi-Fi if you later want it.

**Honest caveats:** CSI on ESP32 is powerful but the tooling is more "engineering project" than "install-and-forget." The ecosystem (e.g., **ESPectre**, referenced by esp-csi) does show real **motion detection + Home Assistant** integration — so a $3 ESP32 + Home Assistant can genuinely become a motion sensor. But per-node it's still **one anchor → presence/motion**, not x,y.

- **Cost:** ~$2–5 per ESP32 board.

### 4.2 OpenWrt router — CSI/station sensing without a Pi

If you can install **OpenWrt** on a router, the router itself becomes the sensing node — best if you have a spare router and are willing to reflash it. This is the "no extra hardware" path and gives the *best* single-node fidelity because a router has multiple antennas and is the natural traffic hub.

- **Honest caveat:** *Your home router is a Huawei gateway you cannot admin (no password)*. So OpenWrt on *that* router is blocked. It only works if you add your own OpenWrt-capable router as a second AP or as a dedicated sensor. **Cost:** a supported router ~$30–60 (or $0 if you already own one).

### 4.3 BLE beacon scan — cheap, no sudo, but it is *not* Wi-Fi

The rule in your project was **Wi-Fi only**, so this is listed for completeness. Scanning BLE beacons / advertisements is the **lowest-effort presence** option and needs **no sudo** (BLE scanning is user-accessible). But:

- It detects **devices broadcasting BLE** (phones with BLE on, trackers, smart devices) — again **device presence**, not human presence.
- It gives **proximity** (RSSI → ring) only; no CSI, no motion signature, no x,y.

**Note on a Pi:** a Pi can do BLE scanning out-of-the-box (it has Bluetooth), so if you relax the Wi-Fi-only rule, the Pi path becomes much simpler. **Cost:** $0 on a Pi.

### 4.4 UWB (Ultra-Wideband) — high accuracy, likely overkill

UWB gives **centimeter-level ranging** (Apple U1/U2 chips, phone-to-tag). If you wanted *true* precision it would be the gold standard.

- **Honest caveat:** Overkill for "is someone in the room." Requires UWB tags/anchors and UWB-capable phones. The Aqara/consumer radar alternatives get you "good enough" presence for a tenth the instrumentation. Not recommended unless you actually need cm-level position. **Cost:** ~$10–30 per anchor node, more to cover a home.

### 4.5 Consumer mmWave presence sensors — the pragmatic "presence, even when still" winner

This is the honest best answer if **what you want is human presence** (including a *stationary* person reading on the couch) rather than raw RF tinkering.

The **Aqara Presence Sensor FP2** is the current reference product (Source: [aqara.com](https://www.aqara.com/en/product/presence-sensor-fp2/)):

- **mmWave radar** (not Wi-Fi).
- Covers up to **40 m²**, configurable into **up to 30 zones / 320 cells**, tracks **up to 5 people**.
- **Detects presence even when the person is still** (a key improvement over PIR, which only sees *moving* warm bodies — this is exactly where Wi-Fi CSI/association also struggles).
- Native **HomeKit / Home Assistant / Alexa / Google / Matter**, and does **fall detection** (ceiling mount).
- Requires **wired constant power** — not battery.
- **Cost:** ~$50–100 class.

**Why this matters to your honesty requirement:** For *occupancy/presence*, a $60 mmWave sensor **beats a CSI science project** for reliability — especially for a **still** person. The trade-off: it is **not "free Wi-Fi magic"** (it needs its own hardware + power + placement), and it does **not** localize on your map — it reports "zone/cell," not a Wi-Fi x,y.

---

## 5. Recommendation ladder: presence/motion vs. 2-D localization

Split your goal. These are two different problems with two different price points.

### Ladder A — Presence / motion (is a human in the room?)

| Tier | Cost | What you get | Honest limits |
|---|---|---|---|
| **$0 (you already own it)** | — | CSI on your own Pi (PiSense route) or a BLE scan | Engineering effort; still-person detection is hard; single-node = no position |
| **$10** | ~$2–5 ESP32 | ESP-CSI + Home Assistant → motion/presence events | One node; no x,y; needs setup |
| **$50** | ~$50–100 | **Aqara FP2 mmWave** → reliable human presence, *including still*, zone/cell, HomeKit/HA + fall detection | Wired power; reports zone, not Wi-Fi coordinates |

**Recommended (presence):** If you just want "is someone in the room," the **$50 mmWave sensor (Aqara FP2)** is the most reliable, lowest-friction honest answer — it solves the *still-person* gap that neither Wi-Fi association nor a single Pi can. The **$0/$10 CSI path** is the right answer if you want it *for free and to learn / to keep it Wi-Fi-native*, accepting the effort and the still-person weakness.

### Ladder B — 2-D localization (where is the person?)

| Approach | Cost | Accuracy | Honest reality |
|---|---|---|---|
| Your current single-anchor (Mac/router) | $0 | Distance ring only ±~1.5 m | Already have it; cannot give x,y |
| **2–3 CSI nodes (Pis/ESP32s) trilateration** | $0–$20 (plus your Pi) | ~1–3 m | The realistic path to actual x,y per *device* |
| Router CSI (OpenWrt / 802.11bf router) | $30–60 (new router) | Best single-node | Blocked by your locked Huawei gateway unless you add your own router |
| UWB | $10–30/node | cm-level | Overkill for a room |

**Recommended (localization):** Deploy **2–3 CSI nodes** (your Pi + 1–2 ESP32s) and do **trilateration on device RSSI / CSI**. That is the only realistic route to drawing a *person* (not just a router) on the Canvas map at x,y. It uses the Pi you already own, stays Wi-Fi-native, and upgrades "associated" → "measured."

### Bottom-line recommendation

> **Do this:** Start with the **$0 Pi** — enable monitor mode (patch firmware for your model if needed), run a CSI/probe sniff (PiSense or ESPectre-style), and emit the data over HTTP/MQTT. That upgrades your map's "associated" pins into something *measured*. If you find still-person presence matters more than the map, add an **Aqara FP2 (~$60)** for reliable occupancy. **Only** go to 2–3 nodes + trilateration if you genuinely need x,y coordinates of a person.

---

## 6. Practical integration into the existing HTML page

Your current pipeline is:

```
livescan.swift (CoreWLAN) → d = 10^((−40 − rssi)/(10·3.5)) → live_data.json → wifi_map_live.html (poll every 3 s, draw Canvas)
```

The existing JSON schema is `{ts, aps:[{ch,ssid,rssi,dist}]}` and the HTML maps SSIDs → id via `parafiber→PF, tp-link→TP, wirelessnet→WN`. A sensor node would **extend** this schema — it should never require changing the star-of-the-show Canvas drawing, only feeding it richer input.

### 6.1 How a sensor feeds in — three transports

A Pi/ESP32 sensor can push its result into the page any of these ways:

- **HTTP (simplest, matches your existing poll):** The sensor runs a tiny HTTP server that *returns* the same shape you already consume; or better, you **write to `live_data.json`** (or a sibling `presence.json`) that the same HTML polling loop reads. This is the least invasive — no JS changes, just a new producer.
- **MQTT (scalable):** The sensor publishes to a topic like `home/living/presence` or `home/living/device/<mac>/rssi`. An MQTT→`live_data.json` bridge (a tiny script or Home Assistant) subscribes and re-emits the file. Good when you add multiple nodes.
- **LAN/local API:** The HTML fetches from `http://<pi-ip>/presence` directly (add CORS). Note the home network is `192.168.18.0/24`; your Pi/ESP32 must be reachable on the LAN and the page's fetch target updated accordingly.

### 6.2 What the new data would look like (extending the schema)

Extend the JSON so the map can draw (a) measured presence and (b) an optional measured *position*, while leaving the existing `aps[]` array untouched:

```json
{
  "ts": 1730000000,
  "aps": [ { "ch": 36, "ssid": "ParaFiber", "rssi": -48, "dist": 3.1 } ],
  "sensors": [
    {
      "kind": "csi",
      "node": "pi-living",
      "rssi": -55,
      "motion": true,
      "presence": "active",
      "confidence": 0.8,
      "pos": { "x": 2.1, "y": 3.4 }
    }
  ],
  "devices": [
    { "mac": "aa:bb:cc:dd:ee:ff", "name": "Maryl-phone", "mode": "measured", "zone": "living", "pos": { "x": 1.2, "y": 4.0 } }
  ]
}
```

### 6.3 How the map upgrades

- **Today:** `Maryl` / `Phone` are `"associated"` → pinned near their serving AP. The Mac is "measured" via the path-loss ring.
- **After a sensor:** `Maryl` / `Phone` can become `"measured"` (real RSSI from the node) or `"presence: active"` (motion detected), and if you have 2+ nodes, `pos.x/y` gets populated so the Canvas can draw an actual *person marker* instead of an assumed pin.

**Integration constraints to respect:**
- Keep the poll cadence at 3 s (don't make the sensor produce faster than the page reads, and don't block the page on a dead sensor — make the sensor data **best-effort**; if `sensors` is missing, fall back to today's `associated` pins).
- Do **not** remove the existing `aps[]`/path-loss logic — the routers are the reference frame. Localization from the sensor is only meaningful *relative to* the same router positions the map already draws.

---

## 7. Summary

- **CSI/Wi-Fi sensing** is real and standardized (IEEE 802.11bf) and genuinely detects **motion/presence** — but it is **not** automatically 2-D localization. Media conflates the two (Wikipedia 802.11bf: Detection vs. Localization vs. Recognition vs. Estimation).
- **A device associating with the router** gives only **device presence + a distance ring** to *one* AP. It does **not** prove a human is present, and one anchor can never yield x,y. That is exactly where your current project stands — only the Mac is truly measured.
- **A Pi with sudo** unlocks monitor mode / probe sniffing / CSI that the Mac can't do. Real references: **PiSense** (Pi 4B CSI occupancy) and Hackster's "Wi-Fi Sensing via Raspberry Pi." Watch firmware/monitor-mode support per model — older Pi Wi-Fi chips often need a `nexmon` patch.
- **Best alternatives by cost:** ESP32 CSI (~$2–5, effortful but Wi-Fi-native) · OpenWrt router (~$30–60, but your gateway is locked) · BLE scan ($0 on Pi, no sudo, but not Wi-Fi) · UWB (overkill) · **Aqara FP2 mmWave (~$50–100)** — the most reliable *human presence* including a **still** person.
- **Recommendation ladder:** **Presence/motion** → $0 Pi CSI, or best-effort $60 mmWave sensor. **2-D localization** → **2–3 CSI nodes + trilateration** is the only honest path to drawing a person at x,y; UWB only if you need cm precision.
- **Integration:** A sensor pushes HTTP / MQTT / LAN data into an extended `live_data.json`-style payload; the `wifi_map_live.html` poll loop reads it and upgrades `"associated"` pins to `"measured"` / `"presence"`, with optional `pos.x/y` once 2+ nodes exist.
