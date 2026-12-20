# CODEPLUGGER — Onboarding Guide

## What This Project Does

Automates generation of DMR radio codeplugs for the **Baofeng DM-32UV** radio.
Pulls repeater data from multiple sources (RadioID, BrandMeister, RadioReference,
local SQLite database that the user fills), and produces a ZIP of CSV files
importable into the DM-32UV CPS programming software.

Both a **CLI tool** and a **web interface** (CODEPLUGGER) are fully working.

---

## Environment

- **Python**: Must use `python3.12` — the system `python3` is 3.14 and lacks the
  required packages. Run everything as `python3.12`.
- **Install deps**: `pip3 install -r requirements.txt`
- **Key deps**: `httpx`, `fastapi`, `uvicorn`, `pdfplumber`

---

## Project Structure

```
dmr-codeplug/
├── main.py                      # CLI entry point (argparse)
├── import_data.py               # Repeater DB import tool (PDF)
├── requirements.txt
├── CHANGELOG.md
├── LESSONS_LEARNED.md
├── ONBOARDING.md                # This file
├── codeplug/
│   ├── __init__.py
│   ├── models.py                # Dataclasses: Talkgroup, Repeater, Channel, Zone, etc.
│   ├── radioid.py               # RadioID.net API client
│   ├── brandmeister.py          # BrandMeister API client + caching
│   ├── radioreference.py        # RadioReference.com SOAP API client
│   ├── repeater_db.py           # SQLite repeater DB (analog + digital repeaters)
│   ├── pdf_import.py            # PDF parser for regional repeater directories
│   ├── defaults.py              # TG abbreviations, network prefixes, fallback TG lists
│   ├── builder.py               # CodeplugBuilder: assembles codeplug from repeater data
│   └── csv_export.py            # Writes the 4 DM-32UV CSV files + README.txt
└── web/
    ├── app.py                   # FastAPI backend
    └── static/
        ├── index.html           # Single-page dark-themed UI
        └── logo.png             # CODEPLUGGER logo
```

---

## Running the Web App

```bash
cd /home/jim/dmr-codeplug
python3.12 -m uvicorn web.app:app --reload --port 8000
# Open http://localhost:8000
```

---

## Running the CLI

```bash
python3.12 main.py \
  --dmr-id 3179879 \
  --city "Chicago" --state Illinois \
  --locations "Dyer,Indiana" "Gary,Indiana" "Crown Point,Indiana" "Valparaiso,Indiana" \
  --networks BrandMeister DMR-MARC Tristate \
  --max 40 \
  --hotspot --hs-tgs 91 93 3117 3118 9 310 312 \
  --out ./my_codeplug
```

---

## Repeater Database

The local SQLite database is `~/.config/codeplugger/repeaters.db` (see `DATA_DIR` in `codeplug/paths.py`).
It is created empty and is never committed or packaged. One table, `repeaters`, with a UNIQUE constraint on
`(rx_freq, tx_freq, callsign, state)`. README.md, "Your own data", explains how to fill it.

---

## Config File

`~/.config/dmr-codeplug.json` — API credentials:
```json
{
  "brandmeister_api_key": "eyJ0eXAi...",
  "radioreference_app_key": "a476798c-40db-11f1-bb32-0ef97433b5f9",
  "radioreference_username": "...",
  "radioreference_password": "..."
}
```

**Never commit this file.** BM API key is also read from env var `BM_API_KEY`.

## BrandMeister Cache Files (auto-managed)

- `~/.config/dmr-codeplug-bm-devices.json` — all BM devices (~32K entries)
- `~/.config/dmr-codeplug-bm-talkgroups.json` — BM talkgroup catalog (~1,750 entries)

In Docker these live in the `bm-cache` volume mounted at
`/home/codeplugger/.config`.

Use `--refresh-bm` (CLI) to force refresh.

---

## Data Flow

```
RadioID API
    ↓ search_repeaters(state, city, networks)
    ↓ network alias expansion (NETWORK_ALIASES covers all ipsc_network spellings)
    ↓ deduplicate by callsign across locations
BrandMeister API (cached)
    ↓ verify repeater is on BM (build_repeater_index)
    ↓ load official talkgroup catalog
    ↓ GET /v2/device/{bm_id}/talkgroup/ — per-device static TG config (future)
RadioReference SOAP API
    ↓ zip-code → city/state/coordinates
    ↓ county amateur frequencies (FM, 2m/70cm only)
Local repeater DB (~/.config/codeplugger/repeaters.db, starts empty)
    ↓ analog repeater search by state
CodeplugBuilder
    ↓ build contacts, channels, zones per repeater
    ↓ TG name: BM catalog > RadioID description > TG_ABBREV fallback > T{id}
    ↓ enforce MAX_NAME_LEN = 12 on all names
csv_export
    ↓ write CSV files + README.txt → ZIP
User imports: DMR ID → Talk Groups → Channels → Zones
```

---

## Key Design Decisions

### Name Length Limit: 12 Characters

All channel names, zone names, contact names, and talkgroup names are capped at
**12 characters** (`MAX_NAME_LEN = 12` in `builder.py`). This is stricter than
the radio's actual limit to keep names readable on the small LCD.

**Naming rules:**
- Channel name: `{city_abbr}{freq_suffix} {tg_abbr}` — e.g. `ChiPtWav BM`
- Zone name: `{city}{freq_suffix} {network_prefix}` — e.g. `Chicago975 BM`
- Contact/TG name: `{abbr}` or `{abbr} {id}` — ID appended only when `len(abbr) ≤ 3`
  (short abbreviations like `WW`, `NA`, `IL` need the ID to distinguish similar TGs;
  longer words like `Parrot`, `Local`, `Calling` are self-identifying)
- Disambiguation: counter appended as `{base[:12-len(str(n))]}{n}`

### Parrot TG Must Be Private Call

BrandMeister Parrot (diagnostic echo-back tool) is **silently ignored as a Group Call**.
It only works as a **Private Call**.

- **9990** — worldwide BM Parrot (primary)
- **310997** — US regional Parrot (MCC 310 + suffix 997); also Private Call
- **9998** — legacy alias; kept in TG_ABBREV for compat

`PRIVATE_CALL_TGS = {9990, 9998, 310997}` in `defaults.py`. Contacts for these IDs
use `call_type="Private Call"` in `builder.py`.

### Network Alias Expansion

RadioID `ipsc_network` is self-reported with inconsistent spellings. `NETWORK_ALIASES`
in `web/app.py` maps canonical UI labels to all observed variants:

- **BrandMeister**: "BrandMeister", "Brandmeister", "BRANDMEISTER", "BM", etc.
- **DMR-MARC**: "DMR-MARC", "MARC", "ChicagoLand-CC", "Chicagoland-CC", "chi-dmr",
  "DMR-IL", "Chicagoland C-Bridge", "Chicago Land", "chicago land cc ", etc.
- **Tristate**: "Tristate", "TriState", "TriStateDMR", "TriSTateDMR"

Without this expansion, searching for DMR-MARC returns ~8 IL results instead of ~43.

### Analog Repeaters

- Sourced from: local repeater DB + RadioReference SOAP API
- Filtered to 2m (144-148 MHz) and 70cm (420-450 MHz) only — DM-32UV can't TX on 6m or 220
- CTCSS encode-only (no decode) — standard ham practice unless directory says otherwise
- All grouped into a single "Analog" zone in the codeplug

### RX Groups

RX groups are generated (3-column CSV: No., RX Group Name, Contact Members pipe-separated)
but all channels use `rx_group="None"`. This is correct for `GroupCall Match = Off`
(the recommended ham setting). Re-enable when per-repeater RX filtering is needed.

---

## Web UI User Flow

1. **DMR ID** — enter DMR ID, fetches callsign/name/location from RadioID
2. **Locations** — add city/state pairs; also supports US zip code lookup
3. **Networks** — BrandMeister, DMR-MARC, Tristate checkboxes
4. **Find Repeaters** — searches RadioID with network alias expansion; shows BM verification
5. **Analog Repeaters** — searches local DB + RadioReference; checkable table
6. **Hotspot Talkgroups** — BM catalog accordion + manual TG entry (name + TG number)
7. **Options** — TX power, hotspot frequency
8. **Legal Disclaimer** — checkbox + initials required
9. **Generate & Download** — returns `codeplug_{callsign}.zip`

### API Endpoints

```
GET  /                          → Serves index.html
GET  /api/hotspot-talkgroups    → Grouped BM TG catalog
POST /api/lookup-user           → { dmr_id } → { callsign, name, city, state }
GET  /api/lookup-zip/{zip}      → { city, state, lat, lon } via RadioReference
POST /api/search-repeaters      → { locations, networks } → [DMR repeater list]
POST /api/search-analog         → { locations } → [analog repeater list]
POST /api/generate              → full generate request → ZIP download
```

---

## DM-32UV CSV Import Order

**Critical:** The CPS requires this exact import sequence:

1. **DMR ID** (`dmr_id.csv`)
2. **Talk Groups** (`talk_groups.csv`)
3. **RX Group Lists** (`rx_group_lists.csv`) — only shipped when non-empty
4. **Channels** (`channels.csv`)
5. **Zones** (`zones.csv`)

Importing in the wrong order causes `TX Contact` fields to show "None". Skipping
`dmr_id.csv` is worse: the channel `DMR ID` column is a name reference into the
radio's Radio ID table, so on a stock CPS document no channel binds at all and
the radio shows `Null Ch.` for everything. See LESSONS_LEARNED.md.

The downloaded ZIP includes `README.txt` with this info and a legal disclaimer.

---

## Known Issues / TODOs

### BM Per-Device TG Endpoint (Next Up)

`GET /v2/device/{bm_id}/talkgroup/` returns `[{talkgroup, slot, repeaterid}]` —
the static TG configuration for a BM-verified repeater. This should be wired in
as a fallback when RadioID has no TG data for BM repeaters.

Tested manually:
- N9ZD (312361): TG 31172 TS1, TG 312361 TS2
- KD9COF (310963): TG 310963 TS2, TG 3219369 TS2
- N9GPY (311690): TG 31673 TS2, TG 311690 TS2

### Disconnect Channel May Need TS1 Variant

The automatic TG 4000 disconnect channel is hardcoded to TS2. On some repeaters
(especially DMR-MARC), the active TGs may all be on TS1. Should consider following
the "majority" timeslot or generating two disconnect channels.

### HearHam Coverage is Sparse

Only ~5% of HearHam's DMR repeaters have manually entered TG lists. HearHam is useful
for color code discovery but not reliable as a TG data source.

### BM Last-Heard Not Available via REST

The BrandMeister v2 REST API does not expose last-heard data. That data is only
available via the real-time WebSocket feed. Last-heard cannot be used as a
filter to rank repeaters without a streaming connection.

---

## Domain Contacts / Resources

- **RadioID API**: https://radioid.net/api/
- **BrandMeister API v2**: https://api.brandmeister.network/v2
- **BM per-device TGs**: `GET https://api.brandmeister.network/v2/device/{id}/talkgroup/`
- **RadioReference WSDL**: `http://api.radioreference.com/soap2/?wsdl&v=latest`
- **User**: KQ9I (DMR ID: 3179879), Dyer, Indiana
- **User hotspot**: 433.550 MHz simplex, registered on BM as KQ9I
