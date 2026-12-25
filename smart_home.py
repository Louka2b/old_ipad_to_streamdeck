#!/usr/bin/env python3
"""
Smart Home Controller & PC Boot/Shutdown Automation (Govee API v2 + Meross IoT).
- All credentials & synced devices are stored locally in ~/.config/ipad-streamdeck/smarthome.json
  (never committed to git).
- CLI usage (for systemd boot/shutdown hooks):
    python3 smart_home.py run on_boot
    python3 smart_home.py run on_shutdown
"""

import asyncio
import colorsys
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

try:
    import requests
except ImportError:
    requests = None

try:
    from meross_iot.http_api import MerossHttpClient
    from meross_iot.manager import MerossManager
    HAS_MEROSS = True
except Exception:
    HAS_MEROSS = False

IS_WINDOWS = (sys.platform == "win32")

MEROSS_REGIONS = {
    "eu": "https://iotx-eu.meross.com",
    "us": "https://iotx-us.meross.com",
    "ap": "https://iotx-ap.meross.com",
}

GOVEE_BASE = "https://openapi.api.govee.com/router/api/v1"
MATTER_WS_URL = "ws://127.0.0.1:5580/ws"
_govee_session = requests.Session() if requests else None


def _config_path():
    if IS_WINDOWS:
        base = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "ipad-streamdeck")
    else:
        base = os.path.expanduser("~/.config/ipad-streamdeck")
    return os.path.join(base, "smarthome.json")


def _default_config():
    return {
        "govee": {"api_key": ""},
        "meross": {"email": "", "password": "", "region": "eu"},
        "homeassistant": {"url": "", "token": ""},
        "devices": [],
        "automations": {
            "on_boot": {"enabled": True, "actions": []},
            "on_shutdown": {"enabled": True, "actions": []},
        },
        "device_states": {},
    }


_cfg_lock = threading.Lock()


def load_smarthome_config():
    p = _config_path()
    with _cfg_lock:
        if not os.path.isfile(p):
            return _default_config()
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            base = _default_config()
            base["govee"].update(data.get("govee") or {})
            base["meross"].update(data.get("meross") or {})
            base["homeassistant"].update(data.get("homeassistant") or {})
            base["devices"] = data.get("devices") or []
            autos = data.get("automations") or {}
            for k in ("on_boot", "on_shutdown"):
                if isinstance(autos.get(k), dict):
                    base["automations"][k]["enabled"] = bool(autos[k].get("enabled", True))
                    base["automations"][k]["actions"] = list(autos[k].get("actions") or [])
            return base
        except Exception:
            return _default_config()


def save_smarthome_config(cfg):
    p = _config_path()
    with _cfg_lock:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, p)


def get_public_config():
    """Return config safe for UI display (masks raw secrets with boolean flags + last 4 chars)."""
    cfg = load_smarthome_config()
    gkey = cfg["govee"].get("api_key", "")
    mpw = cfg["meross"].get("password", "")
    hatok = cfg["homeassistant"].get("token", "")
    return {
        "has_meross_lib": HAS_MEROSS,
        "govee": {
            "configured": bool(gkey),
            "api_key_hint": ("••••" + gkey[-4:]) if len(gkey) >= 4 else "",
        },
        "meross": {
            "configured": bool(cfg["meross"].get("email") and mpw),
            "email": cfg["meross"].get("email", ""),
            "region": cfg["meross"].get("region", "eu"),
        },
        "homeassistant": {
            "configured": bool(cfg["homeassistant"].get("url") and hatok),
            "url": cfg["homeassistant"].get("url", ""),
        },
        "matter": {
            "online": is_matter_online(),
        },
        "devices": cfg.get("devices", []),
        "automations": cfg.get("automations", _default_config()["automations"]),
    }


def get_ipad_payload():
    """Compact payload sent to iPad app for quick Smart Home controls (only enabled devices)."""
    cfg = load_smarthome_config()
    devs = []
    for d in cfg.get("devices", []):
        if not d.get("enabled", True):
            continue
        devs.append({
            "id": d.get("id", ""),
            "brand": d.get("brand", ""),
            "name": d.get("name", "Device"),
            "type": d.get("type", "light"),
            "has_color": bool(d.get("has_color")),
            "has_brightness": bool(d.get("has_brightness")),
            "snapshots": d.get("snapshots", [])[:8],
            "work_modes": d.get("work_modes", [])[:8],
        })
    return {
        "devices": devs,
        "hasBoot": bool(cfg.get("automations", {}).get("on_boot", {}).get("actions")),
        "hasShutdown": bool(cfg.get("automations", {}).get("on_shutdown", {}).get("actions")),
    }


# ---------------------------------------------------------------------------
# Govee Cloud API v2
# ---------------------------------------------------------------------------
def _govee_headers(api_key):
    return {
        "Govee-API-Key": api_key.strip(),
        "Content-Type": "application/json",
    }


def sync_govee(api_key=None):
    cfg = load_smarthome_config()
    key = (api_key or "").strip() or cfg["govee"].get("api_key", "").strip()
    if not key:
        return False, "Missing Govee API Key", []
    if not requests:
        return False, "Python 'requests' package is not installed", []

    try:
        r = requests.get(f"{GOVEE_BASE}/user/devices", headers=_govee_headers(key), timeout=10)
        if r.status_code != 200:
            return False, f"Govee API HTTP {r.status_code}: {r.text[:160]}", []
        body = r.json()
        raw_devs = body.get("data") or []
    except Exception as e:
        return False, f"Govee connection error: {e}", []

    govee_devices = []
    for item in raw_devs:
        sku = item.get("sku", "")
        dev_id = item.get("device", "")
        name = item.get("deviceName") or f"Govee {sku}"
        caps = item.get("capabilities") or []
        cap_types = []
        snapshots = []
        work_modes = []
        has_color = False
        has_brightness = False

        for c in caps:
            ctype = c.get("type", "")
            inst = c.get("instance", "")
            cap_types.append(f"{ctype}:{inst}")
            if ctype == "devices.capabilities.color_setting" and inst == "colorRgb":
                has_color = True
            elif ctype == "devices.capabilities.range" and inst == "brightness":
                has_brightness = True
            elif ctype == "devices.capabilities.dynamic_scene" and inst == "snapshot":
                opts = (c.get("parameters") or {}).get("options") or []
                for o in opts:
                    snapshots.append({"name": o.get("name", "Snapshot"), "value": o.get("value")})
            elif ctype == "devices.capabilities.work_mode" and inst == "workMode":
                fields = (c.get("parameters") or {}).get("fields") or []
                wm_opts = []
                mv_opts = {}
                for fld in fields:
                    fname = fld.get("fieldName", "")
                    if fname == "workMode":
                        wm_opts = fld.get("options") or []
                    elif fname == "modeValue":
                        for mo in (fld.get("options") or []):
                            mv_opts[mo.get("name", "")] = mo.get("options") or []
                for wm in wm_opts:
                    wname = wm.get("name", "Mode")
                    wval = wm.get("value")
                    sub = mv_opts.get(wname) or []
                    if sub:
                        for so in sub:
                            work_modes.append({
                                "name": f"{wname}: {so.get('name', '')}".strip(": "),
                                "workMode": wval,
                                "modeValue": so.get("value"),
                            })
                    else:
                        work_modes.append({
                            "name": wname,
                            "workMode": wval,
                            "modeValue": 0,
                        })

        # Also query dynamic scenes/snapshots endpoint if supported
        if not snapshots and any("dynamic_scene" in x for x in cap_types):
            try:
                sr = requests.post(
                    f"{GOVEE_BASE}/device/scenes",
                    headers=_govee_headers(key),
                    json={"requestId": str(uuid.uuid4()), "payload": {"sku": sku, "device": dev_id}},
                    timeout=8,
                )
                if sr.status_code == 200:
                    sdata = (sr.json().get("payload") or {}).get("capabilities") or []
                    for sc in sdata:
                        if sc.get("instance") == "snapshot":
                            for o in (sc.get("parameters") or {}).get("options") or []:
                                snapshots.append({"name": o.get("name", "Snapshot"), "value": o.get("value")})
            except Exception:
                pass

        govee_devices.append({
            "id": f"govee:{sku}:{dev_id}",
            "brand": "govee",
            "sku": sku,
            "device": dev_id,
            "name": name,
            "type": "light",
            "has_color": has_color,
            "has_brightness": has_brightness,
            "snapshots": snapshots,
            "work_modes": work_modes,
        })

    cfg["govee"]["api_key"] = key
    prev_enabled = {d.get("id"): d.get("enabled", True) for d in cfg.get("devices", [])}
    for d in govee_devices:
        d["enabled"] = prev_enabled.get(d["id"], True)
    # Keep non-govee devices and replace govee list
    other = [d for d in cfg.get("devices", []) if d.get("brand") != "govee"]
    cfg["devices"] = other + govee_devices
    save_smarthome_config(cfg)
    return True, f"Synced {len(govee_devices)} Govee device(s)", govee_devices


def _govee_send(api_key, sku, device_id, cap_type, instance, value):
    payload = {
        "requestId": str(uuid.uuid4()),
        "payload": {
            "sku": sku,
            "device": device_id,
            "capability": {
                "type": cap_type,
                "instance": instance,
                "value": value,
            },
        },
    }
    sess = _govee_session or requests
    r = sess.post(f"{GOVEE_BASE}/device/control", headers=_govee_headers(api_key), json=payload, timeout=6)
    if r.status_code != 200:
        return False, f"Govee HTTP {r.status_code}: {r.text[:140]}"
    data = r.json()
    if data.get("code", 200) != 200:
        return False, data.get("message", "Govee error")
    return True, "OK"


def _hex_to_int(val):
    if isinstance(val, int):
        return max(0, min(0xFFFFFF, val))
    s = str(val or "#4FC3F7").strip().lstrip("#")
    try:
        return max(0, min(0xFFFFFF, int(s, 16)))
    except Exception:
        return 0x4FC3F7


def control_govee(dev, action, value=None, api_key=None):
    cfg = load_smarthome_config()
    key = (api_key or "").strip() or cfg["govee"].get("api_key", "").strip()
    if not key:
        return False, "Missing Govee API Key"
    sku = dev.get("sku", "")
    did = dev.get("device", "")
    try:
        if action == "on":
            return _govee_send(key, sku, did, "devices.capabilities.on_off", "powerSwitch", 1)
        elif action == "off":
            return _govee_send(key, sku, did, "devices.capabilities.on_off", "powerSwitch", 0)
        elif action == "brightness":
            b = max(1, min(100, int(value if value is not None else 100)))
            return _govee_send(key, sku, did, "devices.capabilities.range", "brightness", b)
        elif action == "color":
            rgb = _hex_to_int(value)
            return _govee_send(key, sku, did, "devices.capabilities.color_setting", "colorRgb", rgb)
        elif action == "snapshot":
            return _govee_send(key, sku, did, "devices.capabilities.dynamic_scene", "snapshot", value)
        elif action == "work_mode":
            if isinstance(value, dict):
                wm_val = {"workMode": int(value.get("workMode", 0)), "modeValue": int(value.get("modeValue", 0))}
            else:
                wm_val = {"workMode": int(value or 0), "modeValue": 0}
            return _govee_send(key, sku, did, "devices.capabilities.work_mode", "workMode", wm_val)
        return False, f"Unknown Govee action: {action}"
    except Exception as e:
        return False, f"Govee error: {e}"


# ---------------------------------------------------------------------------
# Meross IoT
# ---------------------------------------------------------------------------
def _discover_lan_macs(force_ping=False):
    """Map lowercase MAC (without colons) -> IPv4 address from local ARP table."""
    def _read_arp():
        mac_to_ip = {}
        try:
            cmd = ["arp", "-a"] if IS_WINDOWS else ["ip", "neigh"]
            out = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, timeout=3).decode("utf-8", "ignore")
            for line in out.splitlines():
                m_ip = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                m_mac = re.search(r"([0-9a-fA-F]{2}[:-]){5}[0-9a-fA-F]{2}", line)
                if m_ip and m_mac:
                    mac_clean = re.sub(r"[:-]", "", m_mac.group(0)).lower()
                    mac_to_ip[mac_clean] = m_ip.group(1)
        except Exception:
            pass
        return mac_to_ip

    macs = _read_arp()
    if force_ping and not IS_WINDOWS:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("1.1.1.1", 80))
            local_ip = s.getsockname()[0]
            s.close()
            prefix = ".".join(local_ip.split(".")[:3])
            def _ping(i):
                subprocess.run(["ping", "-c", "1", "-W", "1", f"{prefix}.{i}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with ThreadPoolExecutor(max_workers=64) as ex:
                list(ex.map(_ping, range(1, 255)))
            macs = _read_arp()
        except Exception:
            pass
    return macs


def _meross_local_toggle(lan_ip, key, turn_on, channel=0):
    if not requests or not lan_ip or not key:
        return False, "Missing LAN IP or Meross key"
    mid = uuid.uuid4().hex
    ts = int(time.time())
    sign = hashlib.md5((mid + key + str(ts)).encode("utf-8")).hexdigest()
    body = {
        "header": {
            "from": f"http://{lan_ip}/config",
            "messageId": mid,
            "method": "SET",
            "namespace": "Appliance.Control.ToggleX",
            "payloadVersion": 1,
            "sign": sign,
            "timestamp": ts,
        },
        "payload": {
            "togglex": {
                "channel": int(channel or 0),
                "onoff": 1 if turn_on else 0,
            }
        },
    }
    try:
        r = requests.post(f"http://{lan_ip}/config", json=body, timeout=2.5)
        if r.status_code == 200:
            return True, "OK (Local LAN)"
        return False, f"Meross LAN HTTP {r.status_code}"
    except Exception as e:
        return False, f"Meross LAN error: {e}"


async def _meross_sync_async(email, password, region):
    api_url = MEROSS_REGIONS.get(region, MEROSS_REGIONS["eu"])
    client = await MerossHttpClient.async_from_user_password(
        api_base_url=api_url, email=email, password=password
    )
    try:
        cloud_key = getattr(client.cloud_credentials, "key", "") or ""
        http_devs = await client.async_list_devices()
        macs = _discover_lan_macs(force_ping=False)
        # If any Meross MAC is missing from ARP cache, do a quick parallel LAN ping
        if any((hd.uuid[-12:].lower() not in macs) for hd in http_devs):
            macs = _discover_lan_macs(force_ping=True)
        out = []
        for hd in http_devs:
            lan_ip = macs.get(hd.uuid[-12:].lower(), "")
            chs = getattr(hd, "channels", None) or []
            if len(chs) > 1:
                for ch in chs:
                    ch_idx = getattr(ch, "index", 0)
                    ch_name = getattr(ch, "name", "") or f"{hd.dev_name} #{ch_idx}"
                    out.append({
                        "id": f"meross:{hd.uuid}:{ch_idx}",
                        "brand": "meross",
                        "uuid": hd.uuid,
                        "channel": ch_idx,
                        "lan_ip": lan_ip,
                        "name": ch_name,
                        "model": hd.device_type,
                        "type": "plug",
                        "online": str(hd.online_status).lower().endswith("online"),
                        "has_color": False,
                        "has_brightness": False,
                        "snapshots": [],
                        "work_modes": [],
                    })
            else:
                out.append({
                    "id": f"meross:{hd.uuid}",
                    "brand": "meross",
                    "uuid": hd.uuid,
                    "channel": 0,
                    "lan_ip": lan_ip,
                    "name": hd.dev_name or hd.device_type,
                    "model": hd.device_type,
                    "type": "plug",
                    "online": str(hd.online_status).lower().endswith("online"),
                    "has_color": False,
                    "has_brightness": False,
                    "snapshots": [],
                    "work_modes": [],
                })
        return cloud_key, out
    finally:
        await client.async_logout()


async def _meross_control_async(email, password, region, target_uuid, turn_on, channel=0):
    api_url = MEROSS_REGIONS.get(region, MEROSS_REGIONS["eu"])
    client = await MerossHttpClient.async_from_user_password(
        api_base_url=api_url, email=email, password=password
    )
    manager = MerossManager(http_client=client)
    try:
        await manager.async_init()
        await manager.async_device_discovery(meross_device_uuid=target_uuid)
        devs = manager.find_devices(device_uuids=[target_uuid])
        if not devs:
            return False, f"Meross device {target_uuid} offline or not found"
        dev = devs[0]
        await dev.async_update()
        if turn_on:
            await dev.async_turn_on(channel=int(channel or 0))
        else:
            await dev.async_turn_off(channel=int(channel or 0))
        return True, "OK"
    finally:
        manager.close()
        await client.async_logout()


def sync_meross(email=None, password=None, region=None):
    if not HAS_MEROSS:
        return False, "meross-iot not installed (pip install meross-iot)", []
    cfg = load_smarthome_config()
    em = (email or "").strip() or cfg["meross"].get("email", "").strip()
    pw = (password or "") or cfg["meross"].get("password", "")
    rg = (region or "").strip() or cfg["meross"].get("region", "eu")
    if not em or not pw:
        return False, "Missing Meross email or password", []

    try:
        cloud_key, meross_devs = asyncio.run(_meross_sync_async(em, pw, rg))
    except Exception as e:
        return False, f"Meross login/sync error: {e}", []

    cfg["meross"] = {"email": em, "password": pw, "region": rg, "key": cloud_key}
    prev_enabled = {d.get("id"): d.get("enabled", True) for d in cfg.get("devices", [])}
    for d in meross_devs:
        d["enabled"] = prev_enabled.get(d["id"], True)
    other = [d for d in cfg.get("devices", []) if d.get("brand") != "meross"]
    cfg["devices"] = other + meross_devs
    save_smarthome_config(cfg)
    return True, f"Synced {len(meross_devs)} Meross device(s)", meross_devs


def control_meross(dev, action):
    cfg = load_smarthome_config()
    key = cfg["meross"].get("key", "")
    lan_ip = dev.get("lan_ip", "")
    turn_on = (action == "on")
    ch = dev.get("channel", 0)

    # 1. Fast path: Direct Local LAN HTTP (~20-150ms, works even if Meross MQTT broker is down!)
    if key and lan_ip:
        ok, msg = _meross_local_toggle(lan_ip, key, turn_on, ch)
        if ok:
            return True, msg

    # 2. Refresh LAN IP by MAC in case DHCP changed it
    if key and dev.get("uuid"):
        macs = _discover_lan_macs(force_ping=False)
        new_ip = macs.get(dev["uuid"][-12:].lower(), "")
        if new_ip and new_ip != lan_ip:
            ok, msg = _meross_local_toggle(new_ip, key, turn_on, ch)
            if ok:
                for d in cfg.get("devices", []):
                    if d.get("id") == dev.get("id"):
                        d["lan_ip"] = new_ip
                save_smarthome_config(cfg)
                return True, msg

    # 3. Fallback: Cloud MQTT via meross-iot
    if not HAS_MEROSS:
        return False, "meross-iot not installed"
    em = cfg["meross"].get("email", "").strip()
    pw = cfg["meross"].get("password", "")
    rg = cfg["meross"].get("region", "eu")
    if not em or not pw:
        return False, "Missing Meross credentials"
    try:
        return asyncio.run(_meross_control_async(em, pw, rg, dev.get("uuid", ""), turn_on, ch))
    except Exception as e:
        return False, f"Meross error: {e}"


# ---------------------------------------------------------------------------
# Google Home (Routines / Webhooks) & Home Assistant Bridge
# ---------------------------------------------------------------------------
def add_google_home_routine(name, on_url, off_url=""):
    name = (name or "").strip()
    on_url = (on_url or "").strip()
    off_url = (off_url or "").strip()
    if not name or not on_url:
        return False, "Missing routine name or ON webhook URL", None
    cfg = load_smarthome_config()
    dev = {
        "id": "googlehome:" + uuid.uuid4().hex[:8],
        "brand": "googlehome",
        "name": name,
        "type": "routine",
        "on_url": on_url,
        "off_url": off_url,
        "has_color": False,
        "has_brightness": False,
        "snapshots": [],
        "work_modes": [],
    }
    cfg["devices"].append(dev)
    save_smarthome_config(cfg)
    return True, f"Added Google Home routine '{name}'", dev


def set_device_enabled(device_id, enabled):
    cfg = load_smarthome_config()
    for d in cfg.get("devices", []):
        if d.get("id") == device_id:
            d["enabled"] = bool(enabled)
            save_smarthome_config(cfg)
            return True, "Updated"
    return False, "Device not found"


def remove_device(device_id):
    cfg = load_smarthome_config()
    before = len(cfg["devices"])
    cfg["devices"] = [d for d in cfg["devices"] if d.get("id") != device_id]
    if len(cfg["devices"]) == before:
        return False, "Device not found"
    save_smarthome_config(cfg)
    return True, "Device removed"


def control_google_home(dev, action):
    if not requests:
        return False, "Python 'requests' package is not installed"
    url = dev.get("on_url", "") if action != "off" else (dev.get("off_url") or dev.get("on_url", ""))
    if not url:
        return False, "No webhook URL configured"
    try:
        r = requests.post(url, json={"action": action, "device": dev.get("name", "")}, timeout=8)
        if r.status_code >= 400:
            r = requests.get(url, timeout=8)
        if r.status_code >= 400:
            return False, f"Webhook HTTP {r.status_code}"
        return True, "OK"
    except Exception as e:
        return False, f"Google Home webhook error: {e}"


def sync_homeassistant(url=None, token=None):
    if not requests:
        return False, "Python 'requests' package is not installed", []
    cfg = load_smarthome_config()
    base = ((url or "").strip() or cfg["homeassistant"].get("url", "").strip()).rstrip("/")
    tok = (token or "").strip() or cfg["homeassistant"].get("token", "").strip()
    if not base or not tok:
        return False, "Missing Home Assistant URL or Access Token", []
    try:
        r = requests.get(
            f"{base}/api/states",
            headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
            timeout=10,
        )
        if r.status_code != 200:
            return False, f"Home Assistant HTTP {r.status_code}", []
        states = r.json()
    except Exception as e:
        return False, f"Home Assistant error: {e}", []

    ha_devs = []
    for st in states:
        eid = st.get("entity_id", "")
        domain = eid.split(".", 1)[0] if "." in eid else ""
        if domain not in ("light", "switch", "scene", "script"):
            continue
        attrs = st.get("attributes") or {}
        name = attrs.get("friendly_name") or eid
        modes = attrs.get("supported_color_modes") or []
        has_color = any(m in ("rgb", "rgbw", "rgbww", "hs", "xy") for m in modes)
        ha_devs.append({
            "id": f"ha:{eid}",
            "brand": "homeassistant",
            "entity_id": eid,
            "domain": domain,
            "name": name,
            "type": domain,
            "has_color": has_color,
            "has_brightness": (domain == "light"),
            "snapshots": [],
            "work_modes": [],
        })

    cfg["homeassistant"] = {"url": base, "token": tok}
    other = [d for d in cfg.get("devices", []) if d.get("brand") != "homeassistant"]
    cfg["devices"] = other + ha_devs
    save_smarthome_config(cfg)
    return True, f"Synced {len(ha_devs)} Home Assistant entity(ies)", ha_devs


def control_homeassistant(dev, action, value=None):
    if not requests:
        return False, "Python 'requests' package is not installed"
    cfg = load_smarthome_config()
    base = cfg["homeassistant"].get("url", "").strip().rstrip("/")
    tok = cfg["homeassistant"].get("token", "").strip()
    if not base or not tok:
        return False, "Missing Home Assistant credentials"
    eid = dev.get("entity_id", "")
    domain = dev.get("domain") or (eid.split(".", 1)[0] if "." in eid else "homeassistant")
    hdrs = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    try:
        if domain in ("scene", "script"):
            svc = "turn_on"
            payload = {"entity_id": eid}
        elif action == "off":
            svc = "turn_off"
            payload = {"entity_id": eid}
        elif action == "color":
            svc = "turn_on"
            rgb_int = _hex_to_int(value)
            payload = {"entity_id": eid, "rgb_color": [(rgb_int >> 16) & 255, (rgb_int >> 8) & 255, rgb_int & 255]}
        elif action == "brightness":
            svc = "turn_on"
            b = max(1, min(100, int(value if value is not None else 100)))
            payload = {"entity_id": eid, "brightness_pct": b}
        else:
            svc = "turn_on"
            payload = {"entity_id": eid}
        r = requests.post(f"{base}/api/services/{domain}/{svc}", headers=hdrs, json=payload, timeout=8)
        if r.status_code >= 400:
            return False, f"HA HTTP {r.status_code}: {r.text[:120]}"
        return True, "OK"
    except Exception as e:
        return False, f"Home Assistant error: {e}"


# ---------------------------------------------------------------------------
# Direct Matter Local Bridge (python-matter-server on ws://127.0.0.1:5580/ws)
# ---------------------------------------------------------------------------
def is_matter_online():
    try:
        s = socket.create_connection(("127.0.0.1", 5580), timeout=0.4)
        s.close()
        return True
    except Exception:
        return False


def _matter_rpc(command, args=None, timeout=15):
    try:
        import websockets
    except ImportError:
        return False, "Python 'websockets' package is not installed"

    async def _run():
        mid = uuid.uuid4().hex[:10]
        async with websockets.connect(MATTER_WS_URL, open_timeout=5, close_timeout=2) as ws:
            # Server sends initial server_info message immediately on connect
            await asyncio.wait_for(ws.recv(), timeout=5)
            req = {"message_id": mid, "command": command}
            if args is not None:
                req["args"] = args
            await ws.send(json.dumps(req))
            deadline = time.time() + timeout
            while True:
                rem = max(0.5, deadline - time.time())
                raw = await asyncio.wait_for(ws.recv(), timeout=rem)
                msg = json.loads(raw)
                if msg.get("message_id") == mid:
                    if "error_code" in msg:
                        return False, msg.get("details") or f"Matter error {msg.get('error_code')}"
                    return True, msg.get("result")

    try:
        return asyncio.run(_run())
    except Exception as e:
        return False, f"Matter bridge error: {e}"


def sync_matter(custom_names=None):
    ok, nodes = _matter_rpc("get_nodes", timeout=10)
    if not ok:
        return False, str(nodes), []
    cfg = load_smarthome_config()
    existing = {d.get("id"): d for d in cfg.get("devices", []) if d.get("brand") == "matter"}
    custom_names = custom_names or {}

    matter_devs = []
    for node in (nodes or []):
        nid = node.get("node_id")
        if nid is None:
            continue
        attrs = node.get("attributes") or {}
        did = f"matter:{nid}"
        prev = existing.get(did) or {}
        raw_name = (
            custom_names.get(nid)
            or prev.get("name")
            or attrs.get("0/40/5")
            or attrs.get("0/40/3")
            or f"Matter Device #{nid}"
        )
        # Find primary endpoint supporting OnOff cluster (6)
        ep = 1
        for k in attrs.keys():
            parts = k.split("/")
            if len(parts) == 3 and parts[0].isdigit() and int(parts[0]) >= 1 and parts[1] == "6":
                ep = int(parts[0])
                break
        has_color = any(k.startswith(f"{ep}/768/") for k in attrs.keys())
        has_brightness = any(k.startswith(f"{ep}/8/") for k in attrs.keys())
        matter_devs.append({
            "id": did,
            "brand": "matter",
            "node_id": int(nid),
            "endpoint_id": int(ep),
            "name": str(raw_name).strip() or f"Matter Device #{nid}",
            "type": "light" if (has_color or has_brightness) else "switch",
            "online": bool(node.get("available", True)),
            "has_color": has_color,
            "has_brightness": has_brightness,
            "enabled": prev.get("enabled", True),
            "snapshots": [],
            "work_modes": [],
        })

    other = [d for d in cfg.get("devices", []) if d.get("brand") != "matter"]
    cfg["devices"] = other + matter_devs
    save_smarthome_config(cfg)
    return True, f"Synced {len(matter_devs)} Matter device(s)", matter_devs


def pair_matter(code, custom_name=None):
    code = (code or "").strip()
    if not code:
        return False, "Missing Matter pairing code", []
    ok, res = _matter_rpc("commission_with_code", {"code": code, "network_only": True}, timeout=90)
    if not ok:
        return False, str(res), []
    custom_names = {}
    if custom_name and isinstance(res, dict) and res.get("node_id") is not None:
        custom_names[res["node_id"]] = custom_name.strip()
    ok2, msg2, devs = sync_matter(custom_names=custom_names)
    if not ok2:
        return True, "Paired! (Sync failed: " + msg2 + ")", []
    return True, f"Paired & synced! ({len(devs)} Matter device(s))", devs


def control_matter(dev, action, value=None):
    nid = dev.get("node_id")
    ep = int(dev.get("endpoint_id", 1))
    if nid is None:
        return False, "Missing Matter node_id"
    nid = int(nid)

    if action == "off":
        ok, res = _matter_rpc("device_command", {
            "node_id": nid, "endpoint_id": ep, "cluster_id": 6, "command_name": "Off", "payload": {}
        }, timeout=10)
        return (True, "OK") if ok else (False, str(res))

    if action == "brightness":
        b = max(1, min(100, int(value if value is not None else 100)))
        lvl = max(1, min(254, int(round(b * 2.54))))
        ok, res = _matter_rpc("device_command", {
            "node_id": nid, "endpoint_id": ep, "cluster_id": 8,
            "command_name": "MoveToLevelWithOnOff",
            "payload": {"level": lvl, "transitionTime": 0, "optionsMask": 0, "optionsOverride": 0},
        }, timeout=10)
        return (True, "OK") if ok else (False, str(res))

    if action == "color":
        rgb_int = _hex_to_int(value)
        r = ((rgb_int >> 16) & 255) / 255.0
        g = ((rgb_int >> 8) & 255) / 255.0
        b = (rgb_int & 255) / 255.0
        h, s, _ = colorsys.rgb_to_hsv(r, g, b)
        hue = max(0, min(254, int(round(h * 254))))
        sat = max(0, min(254, int(round(s * 254))))
        _matter_rpc("device_command", {
            "node_id": nid, "endpoint_id": ep, "cluster_id": 6, "command_name": "On", "payload": {}
        }, timeout=8)
        ok, res = _matter_rpc("device_command", {
            "node_id": nid, "endpoint_id": ep, "cluster_id": 768,
            "command_name": "MoveToHueAndSaturation",
            "payload": {"hue": hue, "saturation": sat, "transitionTime": 0, "optionsMask": 0, "optionsOverride": 0},
        }, timeout=10)
        return (True, "OK") if ok else (False, str(res))

    ok, res = _matter_rpc("device_command", {
        "node_id": nid, "endpoint_id": ep, "cluster_id": 6, "command_name": "On", "payload": {}
    }, timeout=10)
    return (True, "OK") if ok else (False, str(res))


# ---------------------------------------------------------------------------
# Unified Control & Automations
# ---------------------------------------------------------------------------
def _record_device_state(device_id, is_on):
    try:
        cfg = load_smarthome_config()
        st = cfg.setdefault("device_states", {})
        if st.get(device_id) != bool(is_on):
            st[device_id] = bool(is_on)
            save_smarthome_config(cfg)
    except Exception:
        pass


def get_device_states():
    try:
        cfg = load_smarthome_config()
        return dict(cfg.get("device_states") or {})
    except Exception:
        return {}


def control_device(device_id, action, value=None):
    cfg = load_smarthome_config()
    dev = next((d for d in cfg.get("devices", []) if d.get("id") == device_id), None)
    if not dev:
        return False, f"Device not found: {device_id}"
    brand = dev.get("brand")
    if brand == "govee":
        ok, msg = control_govee(dev, action, value)
    elif brand == "meross":
        ok, msg = control_meross(dev, action)
    elif brand == "googlehome":
        ok, msg = control_google_home(dev, action)
    elif brand == "homeassistant":
        ok, msg = control_homeassistant(dev, action, value)
    elif brand == "matter":
        ok, msg = control_matter(dev, action, value)
    else:
        return False, "Unknown brand"
    if ok:
        act_l = str(action or "").lower()
        if act_l in ("on", "color", "brightness"):
            _record_device_state(device_id, True)
        elif act_l in ("off", "snapshot", "work_mode"):
            _record_device_state(device_id, False)
    return ok, msg


def control_all(action="on"):
    """Turn all enabled devices ON or OFF in parallel."""
    cfg = load_smarthome_config()
    devs = [d for d in cfg.get("devices", []) if d.get("enabled", True)]
    if not devs:
        return True, "No enabled devices", []

    act = "off" if str(action).lower() == "off" else "on"
    results = []
    def _exec(dev):
        ok, msg = control_device(dev.get("id", ""), act)
        return {"device_id": dev.get("id", ""), "action": act, "ok": ok, "message": msg}

    with ThreadPoolExecutor(max_workers=min(6, len(devs))) as ex:
        futs = [ex.submit(_exec, d) for d in devs]
        for fut in futs:
            try:
                results.append(fut.result(timeout=8))
            except Exception as e:
                results.append({"ok": False, "message": str(e)})
    all_ok = all(r.get("ok") for r in results)
    _record_device_state("__ALL_BOOT__", act == "on")
    return all_ok, ("Done" if all_ok else "Some devices failed"), results


def update_automations(automations_dict):
    cfg = load_smarthome_config()
    for k in ("on_boot", "on_shutdown"):
        if isinstance(automations_dict.get(k), dict):
            cfg["automations"][k] = {
                "enabled": bool(automations_dict[k].get("enabled", True)),
                "actions": list(automations_dict[k].get("actions") or []),
            }
    save_smarthome_config(cfg)
    return True, "Automations saved"


def run_automation(trigger_name, force=False):
    """Run 'on_boot' or 'on_shutdown' actions in parallel."""
    cfg = load_smarthome_config()
    rule = (cfg.get("automations") or {}).get(trigger_name) or {}
    if not force and not rule.get("enabled", True):
        return True, f"{trigger_name} disabled", []
    actions = rule.get("actions") or []
    if not actions:
        return True, f"No actions configured for {trigger_name}", []

    # Run different devices in parallel, but actions for the SAME device sequentially
    # (e.g. Color + Brightness on the same Govee light) so neither gets dropped!
    by_dev = {}
    for a in actions:
        by_dev.setdefault(a.get("device_id", ""), []).append(a)

    results = []
    def _exec_dev(dev_acts):
        out = []
        for idx, act in enumerate(dev_acts):
            if idx > 0:
                time.sleep(0.12)
            did = act.get("device_id", "")
            aname = act.get("action", "on")
            ok, msg = control_device(did, aname, act.get("value"))
            out.append({"device_id": did, "action": aname, "ok": ok, "message": msg})
            if aname in ("on", "color") and act.get("brightness") is not None:
                time.sleep(0.12)
                bok, bmsg = control_device(did, "brightness", act.get("brightness"))
                out.append({"device_id": did, "action": "brightness", "ok": bok, "message": bmsg})
        return out

    with ThreadPoolExecutor(max_workers=min(6, max(1, len(by_dev)))) as ex:
        futs = [ex.submit(_exec_dev, d_acts) for d_acts in by_dev.values()]
        for fut in futs:
            try:
                results.extend(fut.result(timeout=10))
            except Exception as e:
                results.append({"ok": False, "message": str(e)})
    all_ok = all(r.get("ok") for r in results)
    if trigger_name in ("on_boot", "on_shutdown"):
        _record_device_state("__ALL_BOOT__", trigger_name == "on_boot")
    return all_ok, ("Done" if all_ok else "Some actions failed"), results


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "run":
        trig = sys.argv[2]
        ok, msg, res = run_automation(trig, force=("--force" in sys.argv))
        print(f"[SmartHome] {trig}: {msg} -> {res}", flush=True)
        sys.exit(0 if ok else 1)
    else:
        print("Usage: python3 smart_home.py run <on_boot|on_shutdown> [--force]")
