"""
Read a WPSD hotspot's own settings through its API (/api/v1, a Bearer token made in the WPSD dashboard), so the
hotspot boxes are filled from the hotspot instead of by hand: its frequencies (the radio's are the other way round),
colour code, DMRGateway dial prefixes and which modes are on.

Only GET requests to three fixed paths are made, and only the fields below are returned, never the hotspot's
answer itself. WPSD uses a self-signed certificate, so it isn't checked. Loopback and link-local addresses are
refused, so the server can't be pointed at itself or a cloud metadata service.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

import httpx

PATHS = {"modes": "/api/v1/dashboard/modes", "mmdvmhost": "/api/v1/config/mmdvmhost",
         "dmrgateway": "/api/v1/config/dmrgateway"}
# The talkgroups each network has on the hotspot (static and dynamic, per slot), from WPSD's managers. Optional: an
# older WPSD without them, or a network that's off, just gives none.
MANAGERS = {"bm": "/api/v1/manage/bm", "tgif": "/api/v1/manage/tgif", "systemx": "/api/v1/manage/systemx"}
NOT_TALKGROUPS = {4000, 9990}   # unlink and parrot: the codeplug makes its own
TIMEOUT = 10.0
NETWORKS = (("tgif", re.compile(r"(?i)tgif")), ("systemx", re.compile(r"(?i)system[ _-]?x")),
            ("brandmeister", re.compile(r"(?i)^bm[_ ]|brandmeister")), ("freedmr", re.compile(r"(?i)freedmr")))
MODES = ("dmr", "ysf", "p25", "nxdn", "m17", "dstar")


class WpsdError(Exception):
    """Shown to the user as it is."""


def base_url(text: str) -> str:
    """scheme://host[:port] from what the user typed (a bare address means https)."""
    text = (text or "").strip()
    if not text:
        raise WpsdError("Enter the hotspot's address, such as https://192.168.1.50.")
    if "://" not in text:
        text = "https://" + text
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        raise WpsdError("That port isn't valid.")
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
        raise WpsdError("Enter the hotspot's address, such as https://192.168.1.50 or https://wpsd.local.")
    host = parts.hostname
    return f"{parts.scheme}://{('[' + host + ']') if ':' in host else host}{f':{port}' if port else ''}"


def _check_host(url: str) -> None:
    host = urlsplit(url).hostname
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise WpsdError(f"{host} couldn't be found from the server.")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise WpsdError("That address can't be used: give the hotspot's own address on your network.")


def _rows(config) -> dict[tuple[str, str], str]:
    if not isinstance(config, list):
        raise WpsdError("That doesn't look like a WPSD hotspot's API.")
    return {(str(r.get("Section", "")), str(r.get("Key", ""))): str(r.get("Value", ""))
            for r in config if isinstance(r, dict)}


def _mhz(hz: str) -> float:
    try:
        value = float(hz)
    except ValueError:
        return 0.0
    return round(value / 1e6, 6) if value > 1e5 else round(value, 6)


def parse(modes: dict, mmdvmhost: list, dmrgateway: list) -> dict:
    """The settings CodePlugger uses, from the three answers."""
    if not isinstance(modes, dict) or not isinstance(modes.get("modes"), list):
        raise WpsdError("That doesn't look like a WPSD hotspot's API.")
    host, gw = _rows(mmdvmhost), _rows(dmrgateway)
    on = {str(m.get("id")): str(m.get("state")) for m in modes["modes"] if isinstance(m, dict)}
    hs_rx, hs_tx = _mhz(host.get(("Modem", "RXFrequency"), "")), _mhz(host.get(("Modem", "TXFrequency"), ""))
    duplex = host.get(("General", "Duplex"), "0") == "1" and hs_rx and hs_tx and hs_rx != hs_tx
    out = {"radio_rx_mhz": hs_tx or hs_rx, "radio_tx_mhz": hs_rx if duplex else 0.0, "duplex": bool(duplex),
           "callsign": host.get(("General", "Callsign"), ""), "modes": {m: on.get(m, "off") for m in MODES},
           "prefixes": {}, "networks": [], "notes": []}
    for key, field in ((("General", "Id"), "dmr_id"), (("NXDN", "Id"), "nxdn_id"), (("DMR", "ColorCode"), "color_code")):
        value = host.get(key, "")
        out[field] = int(value) if value.isdigit() else 0
    # DMRGateway: each enabled network, and the prefix digit of a rule that maps N000001-N999999 to 1-999999
    sections = sorted({s for s, _ in gw if re.fullmatch(r"DMR Network \d+", s)})
    for section in sections:
        if gw.get((section, "Enabled")) != "1":
            continue
        name = gw.get((section, "Name"), section)
        network = next((n for n, pattern in NETWORKS if pattern.search(name)), "")
        prefix = None
        for (s, k), v in gw.items():
            if s == section and k.startswith("TGRewrite"):
                parts = [p.strip() for p in v.split(",")]
                if len(parts) == 5 and parts[1].isdigit() and parts[4] == "999999" and parts[3] == "1" \
                        and int(parts[1]) % 1_000_000 == 1 and 1 <= int(parts[1]) // 1_000_000 <= 9:
                    prefix = int(parts[1]) // 1_000_000
        out["networks"].append({"name": name, "network": network, "prefix": prefix})
        if network in ("tgif", "systemx") and prefix is not None:
            out["prefixes"][network] = prefix
    if out["color_code"] not in (0, 1):
        out["notes"].append(f"The hotspot uses colour code {out['color_code']}; CodePlugger's hotspot channels use 1. "
                            "Set the hotspot to 1, or change the channels after importing.")
    return out


def talkgroups(managers: dict) -> list[dict]:
    """[{network, tg, slot, name, static}] from the managers' answers: each talkgroup once a slot."""
    out, seen = [], set()
    for network, answer in managers.items():
        if not isinstance(answer, dict):
            continue
        for kind in ("static", "dynamic"):
            for t in answer.get(kind) or []:
                if not isinstance(t, dict):
                    continue
                try:
                    tg, slot = int(t.get("tg")), int(t.get("slot") or 2)
                except (TypeError, ValueError):
                    continue
                if not 1 <= tg <= 16_777_215 or tg in NOT_TALKGROUPS or slot not in (1, 2) or (network, tg, slot) in seen:
                    continue
                seen.add((network, tg, slot))
                out.append({"network": network, "tg": tg, "slot": slot, "name": str(t.get("name") or "").strip()[:48],
                            "static": kind == "static"})
    return out


def read(url: str, token: str) -> dict:
    """Ask the hotspot. Raises WpsdError with a message for the user."""
    url = base_url(url)
    if not token:
        raise WpsdError("Save your WPSD API token first (made in the WPSD dashboard).")
    _check_host(url)
    answers = {}
    try:
        with httpx.Client(timeout=TIMEOUT, verify=False, follow_redirects=False,
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}) as client:
            for name, path in PATHS.items():
                r = client.get(url + path)
                if r.status_code in (301, 302, 307, 308) and url.startswith("http://"):
                    raise WpsdError("The hotspot sends the app to HTTPS: use https:// in its address.")
                if r.status_code in (401, 403):
                    raise WpsdError("The hotspot refused the token. Make a new one in the WPSD dashboard and save it.")
                if r.status_code == 404:
                    raise WpsdError(f"That address has no WPSD API ({path} wasn't found). Is it the hotspot, and is "
                                    "WPSD up to date?")
                if r.status_code >= 500:
                    raise WpsdError(f"The hotspot had a problem answering {path} (HTTP {r.status_code}). "
                                    "Check that WPSD is running, then try again.")
                if r.status_code != 200:
                    raise WpsdError(f"The hotspot answered HTTP {r.status_code} for {path}.")
                try:
                    answers[name] = r.json()
                except ValueError:
                    raise WpsdError(f"That doesn't look like a WPSD hotspot's API: {path} didn't send JSON.")
            managers = {}
            for network, path in MANAGERS.items():
                r = client.get(url + path)
                if r.status_code == 200:
                    try:
                        managers[network] = r.json()
                    except ValueError:
                        pass
    except httpx.TimeoutException:
        raise WpsdError("The hotspot didn't answer in time. The server must be able to reach it on your network.")
    except httpx.HTTPError as e:
        from .fetchers import _connect_reason
        raise WpsdError(f"The server couldn't connect to the hotspot: {_connect_reason(e)}. "
                        "It must be on a network the server can reach.")
    try:
        out = parse(answers["modes"], answers["mmdvmhost"], answers["dmrgateway"])
        out["talkgroups"] = talkgroups(managers)
        return out
    except (KeyError, TypeError, AttributeError, ValueError) as e:
        raise WpsdError(f"The hotspot's settings are in a layout this app doesn't expect ({type(e).__name__}: {e}). "
                        "Is WPSD up to date?")
