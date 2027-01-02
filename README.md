# CodePlugger Modified

**Based on [CODEPLUGGER](https://github.com/jimdawdy-hub/codeplugger) by James Dawdy, KQ9I**, used under the
[MIT License](LICENSE). This is a modified copy, not the original, so please don't report its problems there.

This copy contains no repeater or talkgroup data. Those files were removed, including from its Git history; see
[Your own data](#your-own-data).

Automatic codeplug generation for the **Baofeng DM-32UV** (DMR and analog), from repeater, talkgroup and reflector
lists that you download or upload yourself.

**Firmware supported**, chosen in step 2:

| Firmware | What you get | Modes in the codeplug |
|---|---|---|
| **Baofeng factory firmware** | CSV files for Baofeng's DM-32UV CPS (import order in the ZIP's README) | Analog (FM) and DMR |
| **[WaveX](https://wavexradio.com/dm32/)** (custom firmware, 1.4.1 or newer; 1.7+ for the per-mode settings) | Your own WaveX project with the codeplug put in, for the [WaveX CPS](https://wavexradio.com/dm32/cps) | FM, DMR, and P25, NXDN, System Fusion, D-STAR and M17 repeaters and hotspot reflectors |
| **[RadioFoundry](https://radiofoundry.org/)** (open-source firmware) | A qdmr `codeplug.yaml` for the RadioFoundry Codeplug Editor | FM, DMR, and P25 and NXDN hotspot reflectors |

See [WaveX firmware](#wavex-firmware) and [RadioFoundry firmware](#radiofoundry-firmware) for each export.

**Repeaters from RepeaterBook: Data courtesy of [RepeaterBook.com](https://www.repeaterbook.com/).** This project is not
affiliated with or endorsed by RepeaterBook. With your own RepeaterBook token, *Download repeaters* fetches every repeater
RepeaterBook lists for a state (FM, DMR, P25, NXDN, System Fusion, D-STAR and M17) with its details: tones, use,
operational status, landmark, notes, EmComm and linked nodes. RepeaterBook is the first source for what it lists
(frequencies, offset, color code, town and location); RadioID adds DMR networks and talkgroups. Downloads are limited by
RepeaterBook's terms (10 a day and one a state a day, for each account) and deleted after 24 hours; channels in codeplugs
you made, and kept in My files, stay. You can also upload a CSV exported from RepeaterBook's website for analog repeaters.
RepeaterBook's data, downloaded or uploaded, is seen only by the account that added it: RepeaterBook's terms allow no
redistribution.

**Scanner channels from RadioReference, receive only.** In step 7, *Scanner*, pick counties in your states and sign
in with your own [RadioReference.com](https://www.radioreference.com/) Premium login; the password is sent to
RadioReference for that download only and never saved. Add tags (Law Dispatch, Fire-Tac, Aircraft …, or a whole
group such as *Fire*) to download only those: a request a tag instead of one for every list in the county. The app keeps the conventional frequencies the DM-32UV can
receive (FM, narrow FM and DMR; with WaveX also P25, NXDN, the air band as AM, and the control channels of P25 Phase 1
and DMR Tier III trunked systems, which WaveX can follow, with their talkgroups' names (a Phase II system's
Phase I talkgroups only; Capacity Max, Connect Plus and Capacity Plus left out); for a wide-area system
such as a statewide or nationwide one, only the talkgroups within 50 miles of the county). Fully encrypted
frequencies and talkgroups are left out, and so is a trunked system whose talkgroups are all encrypted. Ham and
GMRS repeaters RadioReference lists join step 5's lists (Analog FM, DMR, Other digital, GMRS) instead, marked
*RadioReference*, unless another list already has them. With tags added, they still come (the Ham tag, and the
GMRS repeater outputs searched once a state), unless you untick that. They go into zones by
county and service (*Hampden Fire*, *Hampden Law* …), with transmit locked off on every channel, after a separate
receive-only warning. Only you see what you download, and it's deleted after 24 hours. To save requests, the app
keeps how RadioReference arranges its listings (a county's lists, its agencies and trunked systems) for 30 days,
never the frequencies, and asks before downloading a county again that was downloaded in the last 24 hours with
the same choices. Your own copy needs its own
RadioReference application key (apply at https://www.radioreference.com/account/api/apply), set as
`CODEPLUGGER_RADIOREFERENCE_APPKEY`; the key is never shown or logged.

**GMRS repeaters, for listening only**, from your own [myGMRS.com](https://mygmrs.com/reports) KML exports (one file a
state; only you see them). Every chosen state goes into one list, zones *GMRS*, *GMRS2* … of 64, in the order the page
shows: nearest first when a location is set. Each channel gets the repeater's output and input (+5 MHz) and both tones.
One tick box in the GMRS tab adds the 30 standard GMRS channels too, in zone *GMRS Channels*: GMRS 1-22 simplex (8-14
narrow) and the repeater channels 15R-22R (input +5 MHz), with no tones.
GMRS is not an amateur band: transmitting on it needs an FCC GMRS licence and a radio certified for GMRS (Part 95E), and
the DM-32UV is sold as an amateur radio. So before a codeplug with GMRS channels is made, the page shows a separate
warning that they are for monitoring, which you must confirm.

**Your own repeaters**, of any mode (FM, DMR, P25, NXDN, System Fusion, D-STAR, M17 and GMRS): add a repeater no list
has, or correct one, under step 5's *Your own repeaters*, with its mode's settings (tones; color code, network and
talkgroups; NAC; RAN; DG-IDs; module; CAN). Only you see them. Each joins its mode's list in step 5 (for a state you
chose), marked *Yours* and ticked, and takes the place of a listed repeater with the same callsign and output. P25,
NXDN, System Fusion, D-STAR and M17 ones go into the WaveX export only, like the listed ones.

Every repeater table has a **Miles** column whenever a location is set (step 4's *Measure from*): click it to sort every
state's repeaters by distance. Sorting a table never changes the codeplug's order.

Other sources: RadioID (DMR, P25, NXDN and D-STAR repeaters, IDs and contacts), BrandMeister, NEDECN, DVRef, TGIF,
FreeSTAR, DSTARInfo and your own WPSD hotspot; see [Credits and Data Sources](#credits-and-data-sources).

Runs as a **Docker container**, **from source**, or as a **command-line tool**.

---

## Install — Docker (recommended if you have it)

No need to download the source: the image is published at `ghcr.io/adarack/codeplugger-modified:latest`. Make a
folder with this `docker-compose.yml`, the minimum it needs:

```yaml
services:
  codeplugger-modified:
    image: ghcr.io/adarack/codeplugger-modified:latest
    container_name: codeplugger-modified
    ports:
      - "127.0.0.1:8000:8000"     # sign-in is off by default, so only this computer
    volumes:
      - codeplugger-modified-data:/home/codeplugger/.config   # your database, saved files and keys
    restart: unless-stopped

volumes:
  codeplugger-modified-data:
```

then, in that folder:

```bash
docker compose up -d
```

Then open <http://localhost:8000>. There is no login, so it only listens on this computer.
To update later: `docker compose pull && docker compose up -d`.

The [`docker-compose.yml`](docker-compose.yml) in this repository lists every setting the app has (sign-in, Authentik,
time zone, data folder, secret, API keys), commented out; copy the ones you need. It uses the same published image. To
build the image from a clone of the repository instead, switch to the two commented `build` lines at its top and run
`docker compose up -d --build`.

The image contains no repeater data. Your database is kept in the Compose volume.
Downloading repeater lists needs internet access. Searching them does not.

---

## Install — From Source (Windows, Step by Step)

**If there's no package available for your platform yet, or you prefer to run from source. About 30 minutes the first time.**

### What you'll need

- A Windows 10 or 11 computer
- An internet connection
- About 200 MB of free disk space
- The Baofeng DM-32UV CPS programming software (already installed for use with your radio)

That's it. No accounts, no API keys required.

---

### Step 1 — Install Python (one-time, about 5 minutes)

CodePlugger Modified is written in Python, so you need to install Python first. Python is free.

1. Open your web browser and go to **https://www.python.org/downloads/**
2. Click the big yellow **"Download Python 3.x"** button (any version 3.10 or newer works — at the time of writing that's 3.14)
3. Open the file you just downloaded (it's in your Downloads folder)
4. **VERY IMPORTANT:** at the bottom of the installer window, check the box that says **"Add python.exe to PATH"** — if you skip this, nothing else will work
5. Click **"Install Now"**
6. When it says "Setup was successful", click **"Close"**

**To check it worked:** Press the Windows key, type `cmd`, press Enter. A black window opens. Type:
```
python --version
```
Press Enter. You should see `Python 3.something` (e.g. `Python 3.14.0`). If you see "not recognized as a command," you missed the PATH checkbox in step 4 — uninstall Python and start over.

Close that window when you're done.

---

### Step 2 — Download CodePlugger Modified (one-time, about 1 minute)

1. Go to this project's GitHub page
2. Click the green **"Code"** button (top right of the file list)
3. Click **"Download ZIP"** at the bottom of the menu that pops down
4. Find the downloaded file `codeplugger-modified-main.zip` (in your Downloads folder)
5. Right-click it → **"Extract All..."** → choose a place you'll remember (your Documents folder is a good choice) → click **"Extract"**

You now have a folder like `Documents\codeplugger-modified-main\` with the app inside it.

---

### Step 3 — Install the app's dependencies (one-time, about 2 minutes)

1. Open File Explorer and navigate **into** the `codeplugger-modified-main` folder you just extracted
2. Click on the address bar at the top of File Explorer (where it shows the folder path)
3. Type `cmd` and press Enter — a black Command Prompt window opens, already pointing at the right folder
4. In that window, type exactly:
   ```
   pip install -r requirements.txt
   ```
   and press Enter
5. Wait 1–2 minutes. You'll see a lot of lines scrolling by saying "Collecting..." and "Installing..." — that's normal. When the prompt (`C:\...>`) comes back by itself, it's done.

---

### Step 4 — Start the app (every time you want to use it)

In the same Command Prompt window from Step 3, type:
```
python -m uvicorn web.app:app --port 8000
```
and press Enter.

You should see something like this:
```
INFO:     Started server process [12345]
INFO:     Application startup complete.
INFO:     Uvicorn running on http://127.0.0.1:8000
```

**Leave this window open!** Closing it shuts down the app. You can minimize it, just don't close it.

---

### Step 5 — Use the app

1. Open your web browser (Chrome, Edge, Firefox, whatever you normally use)
2. In the address bar, type: **`http://localhost:8000`** and press Enter
3. The CodePlugger Modified page loads — fill in the form, generate your codeplug, download the ZIP
4. Unzip the downloaded codeplug and import the CSV files into the DM-32UV CPS software in this exact order:
   1. **DMR ID** (`dmr_id.csv`) — do not skip this one, see [Output](#output)
   2. **Talk Groups** (`talk_groups.csv`)
   3. **Channels** (`channels.csv`)
   4. **Zones** (`zones.csv`)

A `README.txt` is included in the ZIP that explains the import order again.

---

### Stopping the app

Click the Command Prompt window, then hold **Ctrl** and press **C** once. The server stops. You can close the window.

### Using it again later

You only have to do Steps 1–3 *once*. To use the app again on another day:

1. Open File Explorer, go to `Documents\codeplugger-modified-main\`
2. Click the address bar, type `cmd`, press Enter
3. Type `python -m uvicorn web.app:app --port 8000` and press Enter
4. Open your browser to `http://localhost:8000`

---

### Troubleshooting

| Problem | Fix |
|---|---|
| `'pip' is not recognized` | You missed the "Add Python to PATH" checkbox in Step 1. Uninstall Python from Settings → Apps, then redo Step 1 with the box checked. |
| `'python' is not recognized` | Same as above. |
| `Port 8000 is already in use` | Another program is using port 8000. Use `--port 8001` instead, then visit `http://localhost:8001` |
| Browser says "This site can't be reached" | The Command Prompt window is closed. Restart it (Step 4). |
| "Permission denied" during pip install | Right-click Command Prompt and choose "Run as administrator", then redo Step 3. |
| Need help | Open an issue at your own copy's issue page |

---

## What the app does

The page runs top to bottom in one column:

1. Under **Your Call Sign**, enter your call sign, DMR ID or NXDN ID and press **Look Up**: the others, your name and
   town are filled in from RadioID.net's DMR and NXDN lists. When a call sign has several DMR IDs, pick this radio's.
   The NXDN ID goes into RadioFoundry codeplugs, and into a WaveX project that has none
2. Choose your radio's **firmware**: Baofeng's, WaveX or RadioFoundry. For WaveX, pick a WaveX project from My files or choose the file; a chosen file is
   kept in **My files** (which follows, with your kept codeplugs and projects) and picked from there next time
3. Pick one or more **states** to search
4. Choose which **networks** you care about (BrandMeister, DMR-MARC, Tristate). **Data downloads** (your own API keys)
   and **Your repeater lists** follow
5. Press RadioID's **Download repeaters** (and RepeaterBook's, if you have a token), then search. The app shows every DMR repeater saved for those states — check/uncheck to include or exclude. A green ✓BM badge means the repeater, by callsign and frequency, is on the BrandMeister network.
   The **Talkgroups (from)** column says where each repeater's talkgroups come from: **BM** (BrandMeister's own settings),
   **NEDECN** (its pages), **RadioID** (entered by hand, may be old) or **none** (the network's defaults); "→ BM" and
   "BM when made" mean BrandMeister's own are read when the codeplug is made. Repeaters only BrandMeister lists (linked
   devices whose town and state it can read) are added, marked **BrandMeister only**, and left unticked. The codeplug's
   README says where each repeater's talkgroups came from.
   Click **Search Analog Repeaters** to add FM repeaters from your own local database, once you have filled it. They'll be grouped into zones by state and band — for example "IL 2m Analog", "IN 70cm Analog". When one repeater is listed twice, under two towns within 10 miles of each other with the same frequencies and tone, both rows say **Same channel as …** and only one is ticked (the plainer town name); tick the other instead if you like. Identical settings farther apart are usually two repeaters and are left alone.
6. Under **Talkgroups**, one tab per digital mode the WaveX firmware supports (DMR, NXDN, P25, YSF, M17,
   D-STAR; dPMR is left out, as it is hardly used in North America). With Baofeng's factory firmware chosen in step 2 only the DMR tab shows, since that firmware does analog, APRS
   and DMR; picks on the other tabs are kept for when WaveX is chosen again. On the **DMR** tab, pick hotspot talkgroups from the BrandMeister catalog (1,700+ TGs grouped by Wide Area, US States, Countries, Language, Activity, etc.) — each category has a "Select All" checkbox.
   The **TGIF** and **SystemX** sub-tabs list those networks' talkgroups once downloaded; ticked ones go in "HS TGIF" and
   "HS SystemX" zones, each ending with its network's disconnect. A hotspot reaches these networks through its dial plan,
   which puts a digit in front of their numbers: WPSD's usual plan uses 5 for TGIF and 4 for SystemX, so TGIF 31665 is
   dialled as 5031665. Change the prefix to match your hotspot, or leave it blank if that network is its main one. Behind a
   prefix only numbers up to 999999 can be dialled, so TGIF's 7-digit talkgroups can't be ticked then.
   The NXDN, P25, YSF and M17 tabs list
   DVRef's reflectors, and FreeSTAR's, once downloaded: each one you tick becomes a hotspot channel in an "HS NXDN", "HS P25",
   "HS YSF" or "HS M17" zone, in the WaveX export only (Baofeng's CPS has no such modes). On P25 and NXDN the channel's
   talk group is the reflector's number, and its name starts with the mode (*NX 97 URF097*, *P25 97 URF097*), as the two
   modes share reflector numbers and names; a YSF room and an M17 reflector are WaveX 1.7 channel settings.
   The **D-STAR** tab lists DSTARInfo's REF reflector modules and what each is used for, once downloaded. Each one you
   tick becomes a channel in an "HS D-STAR" zone (WaveX 1.7 or newer) with the reflector, such as REF030C, kept in the
   channel and linked through the hotspot's module B, the usual one in WPSD and Pi-Star: turn D-Star on there, with RPT1
   module B. D-STAR repeaters come from RadioID (whose list is gathered from DStarUsers.org and D-STAR UK) and
   RepeaterBook, under step 5's "Other digital".
7. Set TX power and hotspot frequency. The boxes are named from the radio's side: "Radio receives on" takes
   the hotspot's TX frequency and "Radio transmits on" its RX frequency (blank for a simplex hotspot). Everything you pick, from networks and repeaters to talkgroups, reflectors
   and options, is saved with your account and comes back on your next visit (the terms of use aren't).
   The repeater searches in step 5 run again by themselves, and the page warns before making a codeplug without repeaters.
8. Under **Generate**, choose what to export and whether to keep a copy in My files, check the summary of your codeplug,
   agree to the terms of use and click **Generate & Download** — you get a ZIP containing the 4 CSV files plus a README.
   First the app checks the codeplug against the chosen radio's limits (WaveX: 4000 channels, 128 zones, 511 talk group
   names ...) and, if something wouldn't fit, lists it and asks before downloading, so you can change your picks first

---

## Optional: your own API keys

Enter keys under "Data downloads" on the page, then press the download button to fill the local database for the states
you picked. Downloads run only when you press a button. Under each button the page says how old that data is, when
RepeaterBook's is deleted, and when it can be downloaded again. Downloads run one at a time, so you can press several
buttons in a row: each waits its turn ("Queued (2)"), using the states you had chosen when you pressed it. Press a
queued button again to take it out of the queue. Each still counts against its site's limits when it runs.

| Site | What you need | What it adds |
|---|---|---|
| [RadioID](https://radioid.net/data-access-guide) | A free personal key, needed to download | Repeaters of every kind it lists (*Download repeaters*): DMR with networks and talkgroups, and P25, NXDN and D-STAR. Your own DMR and NXDN IDs, and an optional contact list. Uses RadioID's daily files, not its API. A day-old file is asked for again with its ETag: when RadioID says it hasn't changed, it isn't sent and the saved lists are kept. Only RadioID's version headers are kept for this; the files are still deleted after a day. |
| [RepeaterBook](https://www.repeaterbook.com/wiki/doku.php?id=api) | Your own token for this app | Repeaters of every kind it lists (*Download repeaters*): FM, DMR, P25, NXDN, System Fusion, D-STAR and M17, with their details. One request a state; deleted after 24 hours |
| [BrandMeister](https://help.brandmeister.network/hotspots/api-manager/) | Nothing. The lists this app uses are public, so a key is optional. Downloaded at most once a day. | Talkgroup names for the hotspot picker, the ✓BM badge, and each BrandMeister repeater's static talkgroups as its sysop set them. These come before RadioID's list, which is often old; RadioID's stays when BrandMeister has none or can't be reached. A repeater is matched by callsign and output frequency, and its answer is kept a day. Linked repeaters only BrandMeister lists are added to the DMR search |
| [TGIF Network](https://tgif.network/talkgroups.php) | Nothing | TGIF's talkgroup list for the TGIF tab. Shared; downloaded at most once a day. |
| [FreeSTAR](https://freestar.network/services/) | Nothing | SystemX's talkgroups for the SystemX tab, and FreeSTAR's NXDN, P25, YSF and M17 destinations for those tabs. Shared; downloaded at most once a day, asking FreeSTAR whether its directory changed (its fair use is 60 requests an hour). |
| [DSTARInfo](http://www2.dstarinfo.com/reflectors.aspx) | Nothing | D-STAR REF reflector modules and what each is used for, for the D-STAR tab. Shared; downloaded at most once a day. Information provided for personal use only; Compilation Copyright DSTARInfo. |
| [WPSD](https://wpsd.radio/) (your own hotspot) | Your hotspot's address and an API token made in its dashboard | Step 8's hotspot frequencies (the radio's are the hotspot's the other way round), the TGIF and SystemX dial prefixes from DMRGateway's rewrite rules, your NXDN ID, the talkgroups linked on it (BrandMeister, TGIF and SystemX, static and dynamic: ticked in step 6, BrandMeister ones not in its catalog added as manual talkgroups; on a duplex hotspot each channel uses the slot the hotspot carries it on), and which modes are on: a codeplug with channels for a mode that is off on the hotspot gets a warning. The server asks the hotspot (only GETs of its settings; nothing is changed), so it must reach it on your network. Loopback and link-local addresses are refused. |
| [DVRef](https://dvref.com/api/v2/) | Your own token from a free DVRef account | Talkgroup names for other DMR networks (DMR-MARC and others), used when a network's own list has none, and reflector lists for YSF, P25, NXDN and M17, plus URFD multimode reflectors as a reference list (each module's letter, mode and description, shown under the talkgroups step and never made into channels, since DVRef doesn't say what to dial to reach a module). Shared and kept, since DVRef's data is CC BY 4.0; downloaded at most once a day. |

**Distance limit.** Under the states, enter "Within ___ miles of" a town such as `Boxford, MA` or a grid square such
as `FN42`. It starts as your DMR ID's town. Distances are measured from the centre of each repeater's town, using the
US Census Bureau's Gazetteer files (public domain), which the app downloads once (about 3 MB) and keeps in its data
folder. Where a list gives a repeater's own coordinates, those are used instead. Villages are placed at the town they
are in, and New York City and Boston neighbourhoods at their city. Repeaters that cannot be placed, such as portable
ones or ones named after a mountain, are marked "? mi"; tick "Hide repeaters whose distance is unknown" (the
default) to leave them out. The app never asks a repeater site for nearby repeaters: it filters the states you
downloaded.

**Name length.** Every name uses as many characters as the chosen firmware keeps: Baofeng's CPS and RadioFoundry 16
for channels, zones and talk groups; WaveX 14 for channels, 16 for zones and 12 for talk group names.

**Repeater names.** A repeater with a call sign is named by its call sign, a three-letter town code and its frequency,
with as many digits as fit: W1TOM in Holyoke on 146.940 is *W1TOM HLY14694* at 14 characters. The town code is the
town's first letter and the next consonants (Holyoke HLY, Agawam AGW, Worcester WRC; East Longmeadow ELN). DMR zones
add the network, in 16 characters: *N1WW GRD14534 NE*. DMR channels are call sign, town code and talk group:
*N1WW GRD MA*, squeezed to *N1WW GRDTAC310* or *N1WW SKYWARN* when it doesn't fit; when one call sign has several
repeaters in a town, the frequency takes the town code's place (*N1ATP 447 WW*, *N1ATP 448 WW*). Hotspot channels keep
their network prefix (*BM WW 91*). When there is no room for the town code, it is left out.

**NEDECN.** "Download NEDECN list" reads the New England Digital Emergency Communications Network's public
repeater sheet and each repeater's page on nedecn.org, about 85 requests spaced out over a minute, at most once a
day. NEDECN's pages have newer talkgroups than RadioID, so where NEDECN lists a repeater (matched by callsign and
frequency) its talkgroups, color code, offset and coordinates are used, and NEDECN repeaters that RadioID lacks are
added. RadioID listings that say NEDECN but are not on NEDECN's list are marked "Not on NEDECN's list".

**Network prefixes.** Talkgroup and zone names start with the repeater's network: BM (BrandMeister), DM (DMR-MARC),
NE (NEDECN), CA (CT-ARES), BX (Bronx-TRBO), NY (NY-DMR), or DMR for any other. Hotspot talkgroups are named for
their network too (BM, since the hotspot talkgroups are BrandMeister's), and a talkgroup your repeaters also carry
shares one contact with them; the hotspot *zones* start with HS ("HS Wide Area", "HS Regional").
Hotspot channels carry no town, so they use as much of BrandMeister's name as fits ("BM Amateur Radio");
state and region names become codes when the whole name won't fit ("BM NH North", "BM N America").
Common misspellings in RadioID's lists are recognised. Only BrandMeister and DMR-MARC repeaters get BrandMeister's
talkgroup names, the private-call parrot and the TG 4000 disconnect channel; other networks keep the names from
their own lists.

**Ham bands only.** DMR repeaters whose receive or transmit frequency falls outside the 2m (144–148 MHz) or 70cm
(420–450 MHz) amateur bands, usually because of a wrong offset in the listing, are left out, and the search says how
many.

**RadioID files** are downloaded only when you press a button or look up a new DMR ID, reused for 24 hours and then deleted.
Only the states you picked and the IDs you looked up are kept. The contact list is for your own radio: don't share it.

**Contacts by continent.** Tick one or more continents under the RadioID key before *Download contacts* to save everyone
registered on them instead of the states in step 3; each continent is one list, and the same daily file serves them all.
Countries are placed with a built-in table (`codeplug/continents.py`); a country it doesn't know is named in the message
so it can be added. In step 8 (Options), tick the continents to put in the codeplug. The DM-32UV takes 50,000 contacts from
Baofeng's CPS (Baofeng's listing) and about 326,000 with WaveX; beyond that the codeplug keeps people in your states
first, then your country, then your continent, and the README says how many were left out. **Whole world** ticks every
continent at once: RadioID's whole user list (about 320,000 people), which fits on a radio running WaveX.

**My files.** Each account has its own files on the server, which only it can see. Tick *Keep a copy in My files* next to
*Generate* to keep each codeplug ZIP there; the download goes ahead even when there is no room. You can also upload a
Baofeng CPS save (`.data`) or a WaveX project (`.json`, from *Backups › Save project*); a project kept there can be chosen
for the WaveX export instead of uploading it each time. Files can be downloaded, renamed and deleted. An account keeps at
most 100 files and 500 MB; deleting an account deletes its files. They are kept under `user-files/` beside the database,
so back up that folder with it. The app checks a `.data` file (the DM-32UV's size and firmware tag) and shows its channel
count, but can't change it: the format is only partly known.

**Compared with the last codeplug.** The app keeps a short summary of each codeplug it makes (zone names and counts of
zones, channels by mode and contacts, not the file), the last 20 for each firmware. After a download it shows what changed
since the last one for the same firmware, and warns when a count fell by a quarter or more or went to none, so a codeplug
missing its analog zones (RepeaterBook's data deleted after 24 hours) or its DMR repeaters is noticed before it is
written to the radio. Step 9 shows what the last one held.

**RepeaterBook comes first for DMR repeaters.** The RepeaterBook download asks for every mode in its one request per
state, so it brings DMR (and P25, NXDN, System Fusion, D-STAR and M17) repeaters along with the analog ones; all of them
are deleted after 24 hours. For a DMR repeater RepeaterBook lists, its frequencies, color code and town are used, and
RadioID (or NEDECN's own list) adds the network and talkgroups, matched by callsign and output frequency. Repeaters only
RadioID lists stay; ones only RepeaterBook lists are added without a network or talkgroups and marked *RepeaterBook
only*. Once RepeaterBook's data is deleted, the list is RadioID's alone.

**Other digital repeaters (WaveX).** With WaveX chosen, step 5 has an *Other digital* tab: RepeaterBook's P25, NXDN,
System Fusion, D-STAR and M17 repeaters for your states, from the same download (deleted with it after 24 hours), and
RadioID's P25, NXDN and D-STAR ones, from its *Download repeaters*. Where both list a repeater, RepeaterBook's values come
first and RadioID's fill the gaps (an NXDN RAN, a D-STAR module). They start unticked. Each one you tick becomes a channel in a zone for its state and mode (*MA P25*, *CT D-STAR* ...), with
what RepeaterBook lists for it, kept as WaveX 1.7 keeps it: the P25 NAC, the NXDN RAN, the System Fusion DG-IDs, the
M17 CAN. NXDN and P25 channels use talk group 1. D-STAR channels route through the repeater's own call on the band's usual
module (C on 2 m, B on 70 cm, A on 23 cm) unless RadioID lists the module; the README names each guess so you can check it. Where RepeaterBook lists no
setting, the radio's own is used, and the README says which.

**Repeater details.** RepeaterBook's download also brings each repeater's details, kept only because CodePlugger
shows or uses them, and deleted with the repeaters after 24 hours:

- **Receive tone.** Tick *Also set the receive tone* on the Analog FM tab and channels get tone squelch where
  RepeaterBook lists the tone the repeater sends. Off by default, so channels stay encode-only.
- **Open, closed or private.** Closed and private repeaters are badged and start unticked.
- **Landmark, emergency nets and nodes.** ARES, RACES, SKYWARN, CANWARN, emergency power, and EchoLink, AllStar,
  IRLP and WIRES node numbers, shown under each repeater.
- **Notes and last update**, and a link to the repeater's RepeaterBook page.

The README in every export has a *REPEATER DETAILS* section with all of this for the repeaters you ticked.

**RepeaterBook approves apps, not just people.** Approval covers one app only, so approval of CodePlugger Modified does not
cover the original CODEPLUGGER or your own modified copy. To use the download button, create your own token for this app under
[API Apps and Tokens](https://www.repeaterbook.com/user/api_apps.php), and don't share it. If this app is not listed there yet,
upload a CSV you exported instead. The app identifies itself with the User-Agent RepeaterBook approved for it. A modified
copy needs its own approval: change `REPEATERBOOK_USER_AGENT` in `codeplug/fetchers.py` to the one approved for it. Downloaded results are deleted after 24 hours, as RepeaterBook requires. Channels you
put in your own codeplug can stay there.

The app limits its own RepeaterBook requests: at most 10 in any 24 hours, 15 seconds apart, and only one for each
state, even if it fails or you delete the results. If RepeaterBook answers "too many requests", nothing was sent, so that
request doesn't count; downloads are paused for as long as it asks, or one hour if it does not say, and the state can
then be requested again. Restarting the app does not reset these limits.

A BrandMeister key can also change the settings of your own hotspots and repeaters, so it is safer not to save one. Without
a key the app contacts BrandMeister only after you press the download button.

Keys belong to an account and are kept in the app's database, encrypted with this server's secret: `CODEPLUGGER_SECRET`
if set (a Fernet key), otherwise `secret.key` in the data folder, made on first use and readable only by the account
that runs the app. Keep that secret with your backups: without it, saved keys cannot be read and must be entered again.
Keys are never sent back to the page. An install from before accounts had its keys in `keys.json`; they are moved into
the first account (`owner`) once, and the file is left as it was, so you can delete it after checking.
With sign-in off (`CODEPLUGGER_AUTH=none`, the default), anyone who can open the page uses that one account and can
use, replace or remove its keys: keep the app on your own network, or turn sign-in on (below). With sign-in off you can
also set keys in the environment, which takes priority: `RADIOID_API_KEY`, `REPEATERBOOK_API_TOKEN` and `BM_API_KEY`.

**Shared lists, except RepeaterBook's.** Everything downloaded or uploaded is shared by everyone using the app, and
searching it or making a codeplug needs no key, with one exception: RepeaterBook's data. This app is approved by
RepeaterBook as a distributed client: each person uses their own token, and RepeaterBook allows no redistribution. So
RepeaterBook repeaters, downloaded or uploaded as a CSV, are seen and used only by the account that added them, and are
deleted with that account. Its limits (10 requests a day, one per state a day) count for each account; requests from the
app stay 15 seconds apart, and a pause RepeaterBook asks for holds for everyone. A key is needed only to ask a site for a
new download, and each download uses the key of the person who asked: RepeaterBook and RadioID need one, NEDECN and
BrandMeister don't. The other download limits are for the whole app, and BrandMeister's talkgroups can be downloaded
once a day. "Your repeater lists" shows who uploaded each list, or who last asked for a download. Anyone can delete their
own uploads and RepeaterBook downloads; only an admin can delete a list a site sent or someone else uploaded. An upload
never changes a repeater a site sent or someone else uploaded: such rows are counted as already in the shared lists. A
new download replaces only that site's rows for the state (for RepeaterBook, only your own), so uploads stay. RadioID
CSVs uploaded before accounts can't be told apart from downloads, so they count as a site's; RepeaterBook CSVs uploaded
then become the first account's. RepeaterBook downloads from before this change become the account that last downloaded
that state.

## Optional: sign-in and several users

Set `CODEPLUGGER_AUTH=local` in the container's environment to turn on the app's own sign-in form.

1. Restart the app and open it. It asks for a **setup code**, which it prints to its log
   (`docker logs codeplugger-modified`, a line starting `[setup]`). Only whoever runs the server can see it, so nobody
   else can make themselves the first admin. The code changes each time the app starts, until an admin is set up.
2. Choose the admin's username and password. The account that held the settings and keys while sign-in was off becomes
   this admin, so nothing has to be entered again.
3. Under **Manage users** at the top of the page, an admin adds people with a temporary password, makes them admins,
   disables them, resets passwords or deletes them. People can't sign themselves up. Everyone can change their own
   password; doing so, or an admin resetting it or disabling the account, signs that account out on other devices.

Rules: the app always keeps an active admin, and admins can't remove their own admin rights, disable or delete
themselves. Deleting an account deletes its settings and keys; lists it uploaded stay, and an admin can delete them.
Without signing in, only the sign-in page opens.

Passwords are stored as salted scrypt hashes. A session is a random token in an HttpOnly, SameSite=Lax cookie that
lasts 30 days from last use; the database keeps only its SHA-256. The cookie is marked Secure when the page is served
over HTTPS, including behind a proxy that sends `X-Forwarded-Proto: https`. After 5 failed sign-ins for a name (or 20
from one address) in 15 minutes, signing in waits for the rest of those 15 minutes. Changes sent from another website's
page are refused.

To turn sign-in off again, remove the setting: everything then belongs to the first admin's account again.

### Signing in through Authentik and Traefik

With `CODEPLUGGER_AUTH=proxy`, the app trusts the sign-in that [Authentik](https://goauthentik.io/) does in front of
it, through Traefik's forward auth. `proxy+local` also keeps the app's own form, for example for when Authentik is
down. Set these too:

| Setting | What it is |
|---|---|
| `CODEPLUGGER_TRUSTED_PROXIES` | Traefik's address as the app sees it, such as `10.10.2.84`, or a network such as `172.20.0.0/16`. Comma-separated. |
| `CODEPLUGGER_PROXY_SECRET` | A random secret of at least 24 characters (`openssl rand -hex 32`), which Traefik adds to each request. |
| `CODEPLUGGER_ADMIN_GROUP` | Authentik group whose members are admins here. Default `codeplugger-admins`. |
| `CODEPLUGGER_USER_GROUP` | Optional: only members of this group (or the admin group) get a new account. |
| `CODEPLUGGER_LOGOUT_URL` | Optional: where Sign out goes to end the Authentik session, such as `https://codeplugger.example.org/outpost.goauthentik.io/sign_out`. |

The app trusts Authentik's `X-authentik-*` headers only when a request comes from a trusted address **and** carries the
secret in `X-CodePlugger-Proxy-Secret`, so someone reaching the app's port directly can't claim to be anyone. The app
refuses to start trusting headers until both are set.

Accounts: the first time someone signs in through Authentik, the app links them to the account with the same
username, or else the same email, that isn't linked yet; otherwise it makes a new account. After that the link follows
their Authentik account even if its username changes. Linking by username or email trusts Authentik's usernames and
emails, so only let Authentik users you trust have the same name or email as an account here. To let people in, bind
them (or a group) to the application in Authentik; anyone Authentik lets through gets an account unless
`CODEPLUGGER_USER_GROUP` is set. Members of the admin group become admins; taking someone out of the group doesn't
remove it here, which an admin does under Manage users. There an admin can also **Unlink** an account so the next
Authentik sign-in links again. Disabled accounts are refused even when Authentik lets them through.

In Authentik, make a Proxy Provider in **Forward auth (single application)** mode for the app's external address,
an Application using it, and add it to the outpost Traefik asks. A Traefik dynamic configuration (file provider) then
looks like this, with your own names and addresses:

```yaml
http:
  middlewares:
    authentik:
      forwardAuth:
        address: http://authentik-server:9000/outpost.goauthentik.io/auth/traefik
        trustForwardHeader: true
        authResponseHeaders:   # Traefik replaces these, so a browser can't send its own
          - X-authentik-username
          - X-authentik-email
          - X-authentik-uid
          - X-authentik-groups
    codeplugger-secret:
      headers:
        customRequestHeaders:
          X-CodePlugger-Proxy-Secret: "the same secret as CODEPLUGGER_PROXY_SECRET"
  routers:
    codeplugger:
      rule: Host(`codeplugger.example.org`)
      entryPoints: [websecure]
      middlewares: [authentik, codeplugger-secret]
      service: codeplugger
      tls: {}
    codeplugger-outpost:   # Authentik's own pages on the same host, without forward auth
      rule: Host(`codeplugger.example.org`) && PathPrefix(`/outpost.goauthentik.io/`)
      entryPoints: [websecure]
      service: authentik
      tls: {}
  services:
    codeplugger:
      loadBalancer:
        servers:
          - url: http://unraid.example.lan:3103
```

Keep the secret out of version control (Traefik can read it from a file or the environment). Behind HTTPS the
session cookie of `proxy+local` is marked Secure automatically, because Traefik sends `X-Forwarded-Proto: https`.

---

## CLI (for power users)

```bash
python main.py \
  --dmr-id 3179879 \
  --city Chicago --state Illinois \
  --networks BrandMeister DMR-MARC Tristate \
  --max 40 \
  --hotspot --hs-tgs 91 93 3117 3118 9 310 312 \
  --out ./my_codeplug
```

Other useful flags:
- `--dry-run` — show what would be generated without writing files
- `--list-hs-tgs` — list available hotspot talkgroups
- `--refresh-bm` — force re-download of BrandMeister cache

---

## Your own data

Everything you add is kept in one folder, `~/.config/codeplugger` (or the folder named by `CODEPLUGGER_DATA`).
In Docker that is `/home/codeplugger/.config/codeplugger`, inside the Compose volume.

**Repeaters** are stored in `repeaters.db`, which is created empty. Fill it under "Your repeater lists" on the page:

| File you download | Used for |
|---|---|
| RepeaterBook, "CSV" under "Maps and data" (`RB_Plain_CSV_*.csv`) | Analog repeater search. Digital-only entries are left out, because the file has no talkgroups. |
| RadioID, repeater CSV | DMR repeater search, if you would rather not use the download button |

A newer file updates the repeaters in it and keeps the rest. You can delete each list on the page. RepeaterBook's
Travel Plus CSV also works, but it does not say which repeaters are digital only, so some can end up saved as analog. Its CHIRP
export does not work here, because it does not say which state a repeater is in. RadioID's CSV does not name networks,
so those repeaters count as "Other or not listed". DCS codes are assumed to be normal polarity.

PDF directories in the formats the program knows can be added from source:

```bash
pip install pdfplumber
python import_data.py --pdf Iowa_RC.pdf
python import_data.py --stats
```

**Hotspot talkgroups** need a list. Either press "Download talkgroups" under "Data downloads", or put your own
`Talkgroups BrandMeister.csv` with the columns `Country`, `Talkgroup` and `Name` in the folder.
Without a list you can still add talkgroups by hand.

Check that each source allows your use before you import it. Don't commit or redistribute the results;
`.gitignore` and `.dockerignore` exclude them.

### Moving your data to another copy (for use offline)

Do the downloads and searches on a server, then take everything to your own copy of CodePlugger (on a laptop in the
field, say): *My files › Move your data to another copy*. **Export my data** makes one ZIP with your settings and
choices, your own repeaters, My files, codeplug history, what you downloaded (RepeaterBook, RadioReference, myGMRS,
your uploads) and the shared lists (RadioID's repeaters and, if ticked, its contacts; NEDECN, DVRef, TGIF, SystemX,
D-STAR, BrandMeister, RadioReference's county lists). In the other copy, **Import an export** brings it in.

- API keys, passwords and other accounts' data are never in the file: enter your keys again in the other copy.
- RepeaterBook's and RadioReference's data keeps the time it was first downloaded, so it is still deleted 24 hours
  after that, in the other copy too; rows already older aren't imported. Your RepeaterBook requests come along, so
  the daily limits still count them. Codeplugs you made stay in My files.
- Settings and choices in the file replace the other copy's; repeaters, files and lists are added, and a list the
  other copy has a newer version of is kept.
- On a server with several accounts, only an admin's import replaces the shared lists.
- The file is for your own use: don't share it.

---

## Output

CSV files for import into the DM-32UV CPS — **in this order:**

| # | File | Import as | Contents |
|---|------|-----------|----------|
| 1 | `dmr_id.csv` | DMR ID / Radio ID | Your radio's own DMR ID and the name every channel references |
| 2 | `talk_groups.csv` | Talk Groups | Talkgroup list (TX Contact references these by name) |
| 3 | `channels.csv` | Channels | One channel per talkgroup per repeater, plus hotspot and analog channels |
| 4 | `zones.csv` | Zones | Per-repeater zones, per-category hotspot zones, per-state/band analog zones |

`rx_group_lists.csv` is only included when the codeplug actually defines RX
groups. Importing a header-only file just asks the CPS to apply an empty table.

### Why the order matters — and why you might see "Null Ch."

The CPS links these files by **name**, not by row number. Import one out of
order and everything referring to it silently points at nothing: TX Contact
goes blank, and zones fill with `Null Ch.`.

The one that catches people is `dmr_id.csv`. A channel's **DMR ID** column is
a *name* pointing into the radio's Radio ID table — it is not the numeric DMR
ID. A factory-fresh CPS document has placeholders there (`Radio 1`, `Radio 2`,
…), so a channel asking for your callsign matches nothing and never binds.

If your CPS build has no DMR ID import option, open the Radio ID list and set
entry 1 to your DMR ID and your callsign by hand, then import channels and
zones again.

### WaveX firmware

If your DM-32 runs [WaveX](https://wavexradio.com/dm32/) (free, open-source custom
firmware), choose **WaveX CPS** next to *For* before generating. The export goes into
your own WaveX project, so first save one: in the [WaveX CPS](https://wavexradio.com/dm32/cps),
read your radio, then choose *Backups › Save project*, and choose that file under
**Your WaveX project**. A project saved before the radio was read has no call sign or
DMR ID, and is refused.

| File | Contents |
|------|----------|
| `wavex_project.json` | Your project with this codeplug's zones, channels and talk group names (WaveX's *PC talk groups*, without the network prefix) in place of the ones it had |
| `wavex_dmr_ids.csv` | Only with saved contacts: the people, as a RadioID user list for WaveX's DMR ID database |

Everything else in the project stays as you saved it: your call sign and DMR ID,
settings, Memories, receive lists, repeater and satellite lists and boot picture. Tick
*Also add the talk groups to the radio's DMR contacts* to add them to the contacts the
project has (255 at most; the project needs DMR contacts read from the radio).

Zones you made yourself in the WaveX CPS, such as a *Home* zone, are kept with their channels, after the codeplug's
own zones (untick *Keep the zones you made yourself* to leave them out). A zone counts as yours when no codeplug this
app made for you had a zone of that name. The page lists WaveX's warnings for those zones: a DMR channel without a talk
group, a name used twice, the same channel twice in a zone, a name longer than 14 characters.

In the WaveX CPS, choose *Backups › Open file*, open `wavex_project.json`, then *Write
to radio*. Names use WaveX's limits: 14 characters for channels, 16 for zones and 12 for
talk group names. The project stays in the page
only: it is not saved on the server. The choice of CPS is remembered for each account;
Baofeng's CPS stays the default.

### RadioFoundry firmware

If your radio runs [RadioFoundry](https://radiofoundry.org/) (open-source, MIT licensed firmware for the DM-32UV
and other radios), choose **RadioFoundry Codeplug Editor** in step 2. The ZIP holds `codeplug.yaml`, a qdmr codeplug
file as RadioFoundry describes it ([its spec](https://radiofoundry.org/docs/spec/qdmr-yaml.html)), and a README. No
project is needed.

In the [Codeplug Editor](https://radiofoundry.org/codeplug/) (Chrome, Edge or Opera), choose *Read from Radio*, then
*Open File* and open `codeplug.yaml`, check the *Problems* tab, then *Write to Radio*. The file's channels, zones,
contacts and RX group lists replace the radio's; its settings and DMR ID database stay, and the editor fills that
database from RadioID.net itself, so saved contacts aren't put in the file. Your DMR ID and callsign come from step 1.

Within RadioFoundry's limits: 1,024 channels, 68 zones of 80 channels, 1,024 contacts, 76 RX group lists of 32 talk
groups, and names of 16 characters; the README lists anything left out. Talkgroups shows the DMR, NXDN and P25 tabs:
P25 and NXDN reflectors become hotspot channels that reach the reflector by its talk group (P25 sends NAC 293 and hears
any; NXDN runs at 4800 bit/s, sends RAN 1 and hears every RAN, as WPSD's defaults). YSF isn't offered, because a
RadioFoundry YSF channel can't choose a room, and its DM-32UV build has no M17. RadioFoundry's project lists P25 and NXDN
on the DM-32UV as built in but not yet checked on the air.

**RX group lists.** RadioFoundry plays a group call only for the channel's own talk group and the channel's RX group
list (or while you hold Monitor). So each repeater gets a list with all its talk groups, used by all its channels, and
each hotspot zone gets one too: on any channel of a repeater you hear every talk group it carries on that time slot.
Repeaters with the same talk groups share a list. Past 76 lists, or 32 talk groups in one, the README says what was left
out. The other exports need no lists: WaveX plays every talk group on a channel without one, and Baofeng's firmware
ignores them with GroupCall Match off.

---

## Features

- **Local repeater database** — starts empty; you decide what goes in it
- **State-only search** — pick states, get all repeaters, choose what you want
- **Per-category hotspot zones** — Wide Area, US States, Countries, Language, Activity, Emcomm, Link — each capped at 64 channels with overflow paging
- **Mandatory disconnect** — every hotspot zone ends with TG 4000 disconnect ('Disc', not Discovery); users can't accidentally omit it
- **Per-state/band analog zones** — separate "IL 2m Analog", "IL 70cm Analog", "IN 2m Analog" zones rather than one giant Analog zone
- **BrandMeister verification** (optional) — cross-references RadioID data against BM device registry
- **Official TG names** — from your own BrandMeister CSV, or the BrandMeister API
- **Parrot Private Call** — TG 9990 and 310997 correctly configured as Private Call (required for echo test)
- **12-char name limit** — clean LCD display on the radio

---

## Running the tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests/
```

`tests/test_dm32_format.py` pins the CSV wire format the DM-32UV CPS expects:
column headers, accepted enum values, name length limits, and — most
importantly — referential integrity between the files. The CPS reports no
errors on a malformed import, it just drops what it cannot parse, so this is
the only feedback loop there is.

---

## Project structure

```
codeplug/
├── models.py          — Dataclasses: Repeater, Channel, Zone, Codeplug, etc.
├── radioid.py         — RadioID.net data files
├── brandmeister.py    — BrandMeister API client + caching
├── bm_talkgroups.py   — BM talkgroup catalog (your CSV or the API)
├── repeater_db.py     — Local SQLite repeater database
├── pdf_import.py      — Regional repeater directory PDF parsers
├── defaults.py        — TG abbreviations, network prefixes
├── builder.py         — CodeplugBuilder: assembles codeplug from repeater data
└── csv_export.py      — Writes the DM-32UV CSV files

web/
├── app.py             — FastAPI backend
└── static/index.html  — Single-page dark-themed UI

tests/
└── test_dm32_format.py — CSV wire-format conformance tests

main.py                — CLI entry point
import_data.py         — Repeater database build tool
Dockerfile             — Container image
docker-compose.yml     — One-command local run
```

---

## Notes

- Tested with the **Baofeng DM-32UV** and its CPS software
- `GroupCall Match = Off` is recommended for ham use — the radio hears all traffic on matching frequency/color code/timeslot regardless of talkgroup
- See `LESSONS_LEARNED.md` for DMR domain knowledge and CPS quirks
- See `ONBOARDING.md` for full architecture and development history

---

## License

MIT License — © 2026 James Dawdy, KQ9I. See [LICENSE](LICENSE) for full text.

---

## Credits and Data Sources

CODEPLUGGER, which this program is based on, would not exist without the work of the amateur radio community:

- **[RepeaterBook](https://www.repeaterbook.com)** — A community-maintained repeater directory. No RepeaterBook data is included here. The app contacts RepeaterBook only when you press the download button with your own token.

- **[RadioID.net](https://radioid.net)** — DMR repeater and callsign data from their daily data files. RadioID is the global registry for DMR IDs. No RadioID data is included here.

- **[US Census Bureau Gazetteer Files](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html)** — Town locations for the distance limit. Public domain, downloaded on first use.

- **[NEDECN](https://nedecn.org/)** — New England repeater list and talkgroups, read from its public sheet and repeater pages when you press the button.

- **[BrandMeister](https://brandmeister.network)** — Live repeater verification and talkgroup catalog via their public API. No BrandMeister data is included here.

- **[DVRef](https://dvref.com/)** — Reflector and talkgroup data provided by DVRef — https://dvref.com/, under [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/). The app shortens talkgroup names to fit the radio. Used as the fallback for talkgroup names after each network's own list. No DVRef data is included here, and DVRef does not endorse this project.

- **[WPSD](https://wpsd.radio/)** — Your own hotspot's settings, read through its API with your token when you press *Read hotspot settings*. Nothing from WPSD is included here.

- **[TGIF Network](https://tgif.network/)** — TGIF's public talkgroup list, downloaded when you press the button. No TGIF data is included here.

- **[RadioReference.com](https://www.radioreference.com/)** — scanner frequencies (receive only), from the
  RadioReference Database Web Service, downloaded with each user's own RadioReference Premium login and this server's
  application key. One user's downloads are never shown to another, and they're deleted after 24 hours. No
  RadioReference data is included here.
- **[myGMRS.com](https://mygmrs.com/)** — GMRS repeaters, from the KML exports each user downloads from myGMRS's
  Reports page and uploads themselves. The app never downloads from myGMRS, and one user's exports are never shown to
  another. No myGMRS data is included here.
- **[DSTARInfo](http://www2.dstarinfo.com/reflectors.aspx)** — D-STAR reflectors and what each module is used for, from DSTARInfo's reflector list (information provided for personal use only; Compilation Copyright DSTARInfo), downloaded when you press the button. No DSTARInfo data is included here.
- **[FreeSTAR Network](https://freestar.network/services/)** — SystemX talkgroups and FreeSTAR's NXDN, P25, YSF and M17 destinations, from the FreeSTAR Network API (GPL-3.0-or-later), downloaded when you press the button. The app shortens names to fit the radio. No FreeSTAR data is included here.

The README in every generated codeplug credits this project, the original CODEPLUGGER and every source above,
whether that codeplug used it or not. A new data source must be added to `DATA_CREDITS` in `codeplug/csv_export.py`;
a test checks that each download the app offers has a credit.

**Software dependencies** (all MIT or BSD licensed):
[FastAPI](https://fastapi.tiangolo.com) · [uvicorn](https://www.uvicorn.org) · [httpx](https://www.python-httpx.org) · [pdfplumber](https://github.com/jsvine/pdfplumber) · [pydantic](https://docs.pydantic.dev)

---

*Not affiliated with Baofeng, BrandMeister, DVRef, RadioID.net, or RepeaterBook.*
