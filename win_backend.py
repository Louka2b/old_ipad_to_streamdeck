"""
Windows 10/11 Backend for iPad 1 Stream Deck Server.
Provides full feature parity with the Linux backend:
- System Monitoring: CPU %, CPU GHz, RAM %/GB, SSD busy %/RW/Free, Network Down/Up,
  GPU Usage, VRAM, Temp, Watts, Clock, Encode %, Decode % (NVIDIA + AMD/Intel PDH + LHM/OHM).
- Audio: Master Volume/Mute, Mic Mute, Per-App Mixer (pycaw), Audio Output Switcher (IPolicyConfig),
  and WASAPI Loopback PCM Audio Streaming to iPad 1 speakers (pyaudiowpatch).
- Monitor Control: Brightness across all monitors + DDC/CI Input Source (monitorcontrol / dxva2).
- System Power: Shutdown & Reboot.
"""

import ctypes
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time

IS_WINDOWS = (sys.platform == "win32")

try:
    import psutil
except Exception:
    psutil = None

_prev_disk = None
_prev_net = None
_gpu_cache = {
    "ts": 0.0,
    "usage": "--%",
    "vram": "--%",
    "enc": "0%",
    "dec": "0%",
    "temp": "--°C",
    "power": "--W",
    "clk": "",
    "cpu_temp": "--°C",
    "nvme_temp": "",
}
_gpu_lock = threading.Lock()
_ipad_sink_active = False
_ipad_sink_lock = threading.Lock()


def is_ipad_speaker_active():
    with _ipad_sink_lock:
        return _ipad_sink_active


def _com_init():
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 1. System Monitoring (CPU, RAM, SSD, Network, GPU, VRAM, Encode/Decode)
# ---------------------------------------------------------------------------
def _fmt_rate(bps_bytes):
    mbps = (bps_bytes * 8.0) / 1_000_000.0
    if mbps >= 100.0:
        return f"{mbps:.0f} Mb/s"
    if mbps >= 1.0:
        return f"{mbps:.1f} Mb/s"
    return f"{bps_bytes / 1024.0:.0f} Ko/s"


def read_cpu_percent():
    if psutil:
        try:
            return f"{int(round(psutil.cpu_percent(interval=None)))}%"
        except Exception:
            pass
    return "--%"


def read_cpu_speed():
    if psutil:
        try:
            f = psutil.cpu_freq()
            if f and f.current:
                return f"{f.current / 1000.0:.1f} GHz"
        except Exception:
            pass
    return ""


def read_ram_detail():
    if psutil:
        try:
            vm = psutil.virtual_memory()
            used_g = vm.used / (1024.0 ** 3)
            tot_g = vm.total / (1024.0 ** 3)
            return f"{int(round(vm.percent))}%", f"{used_g:.1f}/{tot_g:.0f}G"
        except Exception:
            pass
    return "--%", ""


def read_disk_detail():
    global _prev_disk
    busy_pct = "0%"
    rw_str = "0 Ko/s"
    free_str = ""
    try:
        sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
        u = shutil.disk_usage(sys_drive)
        if u.total > 0:
            free_str = f"{u.free / (1024 ** 3):.0f}G libre"
    except Exception:
        pass
    if psutil:
        try:
            io_c = psutil.disk_io_counters()
            now = time.monotonic()
            if io_c is not None:
                tot_bytes = io_c.read_bytes + io_c.write_bytes
                busy_ms = getattr(io_c, "read_time", 0) + getattr(io_c, "write_time", 0)
                if _prev_disk is not None:
                    dt = now - _prev_disk[0]
                    if dt > 0.1:
                        d_bytes = max(0, tot_bytes - _prev_disk[1])
                        d_ms = max(0, busy_ms - _prev_disk[2])
                        mbps = d_bytes / (dt * 1024.0 * 1024.0)
                        if mbps >= 1.0:
                            rw_str = f"{mbps:.1f} Mo/s"
                        else:
                            rw_str = f"{d_bytes / (dt * 1024.0):.0f} Ko/s"
                        pct = int(round(min(100.0, (d_ms / (dt * 1000.0)) * 100.0)))
                        busy_pct = f"{max(0, min(100, pct))}%"
                _prev_disk = (now, tot_bytes, busy_ms)
        except Exception:
            pass
    return busy_pct, rw_str, free_str


def read_net_speed():
    global _prev_net
    if not psutil:
        return "0 Ko/s", "Down 0 Ko/s\nUp 0 Ko/s", "0%"
    try:
        c = psutil.net_io_counters()
        now = time.monotonic()
        if _prev_net is None:
            _prev_net = (now, c.bytes_recv, c.bytes_sent)
            return "0 Ko/s", "Down 0 Ko/s\nUp 0 Ko/s", "0%"
        dt = max(0.1, now - _prev_net[0])
        drx = max(0, c.bytes_recv - _prev_net[1])
        dtx = max(0, c.bytes_sent - _prev_net[2])
        _prev_net = (now, c.bytes_recv, c.bytes_sent)
        rx_bps = drx / dt
        tx_bps = dtx / dt
        tot_mbps = ((drx + dtx) * 8.0) / (dt * 1_000_000.0)
        label = _fmt_rate(rx_bps + tx_bps)
        info = f"Down {_fmt_rate(rx_bps)}\nUp {_fmt_rate(tx_bps)}"
        pct = max(0, min(100, int(round(tot_mbps))))
        return label, info, f"{pct}%"
    except Exception:
        return "0 Ko/s", "Down 0 Ko/s\nUp 0 Ko/s", "0%"


def _poll_nvidia_smi():
    if not shutil.which("nvidia-smi"):
        return False
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,clocks.gr,utilization.encoder,utilization.decoder",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            creationflags=0x08000000 if IS_WINDOWS else 0,
        ).decode("utf-8", "replace").strip()
        if not out:
            return False
        parts = [p.strip() for p in out.splitlines()[0].split(",")]
        if len(parts) >= 6:
            with _gpu_lock:
                _gpu_cache["usage"] = f"{int(float(parts[0]))}%"
                used_g = float(parts[1]) / 1024.0
                tot_g = float(parts[2]) / 1024.0
                _gpu_cache["vram"] = f"{used_g:.1f}/{tot_g:.0f}G"
                _gpu_cache["temp"] = f"{int(float(parts[3]))}°C"
                if parts[4] not in ("", "N/A", "[N/A]"):
                    _gpu_cache["power"] = f"{int(round(float(parts[4])))}W"
                if parts[5] not in ("", "N/A", "[N/A]"):
                    mhz = int(round(float(parts[5])))
                    _gpu_cache["clk"] = f"{mhz / 1000.0:.2f} GHz" if mhz >= 1000 else f"{mhz} MHz"
                if len(parts) >= 8:
                    if parts[6] not in ("", "N/A", "[N/A]"):
                        _gpu_cache["enc"] = f"{int(float(parts[6]))}%"
                    if parts[7] not in ("", "N/A", "[N/A]"):
                        _gpu_cache["dec"] = f"{int(float(parts[7]))}%"
            return True
    except Exception:
        pass
    return False


def _poll_windows_pdh_and_lhm():
    """Poll AMD/Intel GPU Usage, Encode, Decode, VRAM via Windows Performance Counters + optional LibreHardwareMonitor WMI."""
    ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$u3d = 0; $uenc = 0; $udec = 0; $vused = 0; $vtot = 0
$ct = ''; $gt = ''; $gp = ''; $gc = ''; $nt = ''
try {
  $c = (Get-Counter '\GPU Engine(*)\Utilization Percentage').CounterSamples
  foreach ($s in $c) {
    $v = [double]$s.CookedValue
    if ($s.InstanceName -match 'engtype_3D') { $u3d += $v }
    elseif ($s.InstanceName -match 'engtype_VideoEncode|engtype_Encode') { $uenc += $v }
    elseif ($s.InstanceName -match 'engtype_VideoDecode|engtype_Decode') { $udec += $v }
  }
} catch {}
try {
  $m = (Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage').CounterSamples
  foreach ($s in $m) { if ($s.CookedValue -gt $vused) { $vused = [double]$s.CookedValue } }
  # AdapterRAM est plafonne a 4 Go (32 bits) -> lire la vraie VRAM (qwMemorySize) dans le registre
  foreach ($k in Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}' -ErrorAction SilentlyContinue) {
    $q = (Get-ItemProperty $k.PSPath -ErrorAction SilentlyContinue).'HardwareInformation.qwMemorySize'
    if ($q) { if ($q -is [byte[]]) { $q = [BitConverter]::ToUInt64($q,0) }; if ([double]$q -gt $vtot) { $vtot = [double]$q } }
  }
  if ($vtot -le 0) { $ad = Get-CimInstance Win32_VideoController | Sort-Object AdapterRAM -Descending | Select-Object -First 1; if ($ad -and $ad.AdapterRAM -gt 0) { $vtot = [double]$ad.AdapterRAM } }
} catch {}
foreach ($ns in @('root\LibreHardwareMonitor', 'root\OpenHardwareMonitor')) {
  try {
    $sens = Get-CimInstance -Namespace $ns -ClassName Sensor
    if ($sens) {
      foreach ($s in $sens) {
        if ($s.SensorType -eq 'Temperature' -and $s.Name -match 'CPU Package|Core \(Tctl|Tdie' -and -not $ct) { $ct = [math]::Round($s.Value) }
        elseif ($s.SensorType -eq 'Temperature' -and $s.Name -match 'GPU Core' -and -not $gt) { $gt = [math]::Round($s.Value) }
        elseif ($s.SensorType -eq 'Power' -and $s.Name -match 'GPU Package|GPU Core|GPU Total' -and -not $gp) { $gp = [math]::Round($s.Value) }
        elseif ($s.SensorType -eq 'Clock' -and $s.Name -match 'GPU Core' -and -not $gc) { $gc = [math]::Round($s.Value) }
        elseif ($s.SensorType -eq 'Temperature' -and $s.Parent -match 'nvme' -and -not $nt) { $nt = [math]::Round($s.Value) }
      }
      break
    }
  } catch {}
}
Write-Output ("{0}|{1}|{2}|{3}|{4}|{5}|{6}|{7}|{8}|{9}" -f [math]::Min(100,[math]::Round($u3d)),[math]::Min(100,[math]::Round($uenc)),[math]::Min(100,[math]::Round($udec)),[math]::Round($vused/1GB,1),[math]::Round($vtot/1GB,0),$ct,$gt,$gp,$gc,$nt)
"""
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            stderr=subprocess.DEVNULL,
            timeout=3.5,
            creationflags=0x08000000 if IS_WINDOWS else 0,
        ).decode("utf-8", "replace").strip()
        parts = out.splitlines()[-1].split("|") if out else []
        if len(parts) >= 10:
            with _gpu_lock:
                _gpu_cache["usage"] = f"{parts[0]}%"
                _gpu_cache["enc"] = f"{parts[1]}%"
                _gpu_cache["dec"] = f"{parts[2]}%"
                if parts[3] and parts[4] and float(parts[4]) > 0:
                    _gpu_cache["vram"] = f"{parts[3]}/{parts[4]}G"
                elif parts[3]:
                    _gpu_cache["vram"] = f"{parts[3]}G"
                if parts[5]:
                    _gpu_cache["cpu_temp"] = f"{parts[5]}°C"
                if parts[6]:
                    _gpu_cache["temp"] = f"{parts[6]}°C"
                if parts[7]:
                    _gpu_cache["power"] = f"{parts[7]}W"
                if parts[8]:
                    mhz = int(float(parts[8]))
                    _gpu_cache["clk"] = f"{mhz / 1000.0:.2f} GHz" if mhz >= 1000 else f"{mhz} MHz"
                if parts[9]:
                    _gpu_cache["nvme_temp"] = f"{parts[9]}°C"
    except Exception:
        pass


def _poll_lhm_http():
    """Read sensors from LibreHardwareMonitor web server (http://127.0.0.1:8085/data.json)."""
    import json as _json
    import re as _re
    import urllib.request as _ur
    try:
        data = _json.loads(_ur.urlopen("http://127.0.0.1:8085/data.json", timeout=1.0).read().decode("utf-8", "replace"))
    except Exception:
        return False, False
    f = {}

    def num(val):
        m = _re.search(r"-?\d+(?:[.,]\d+)?", val or "")
        return float(m.group(0).replace(",", ".")) if m else None

    def walk(node, path):
        name = node.get("Text", "")
        p2 = path + [name]
        kids = node.get("Children") or []
        if not kids:
            val = node.get("Value", "")
            v = num(val)
            if v is not None and len(p2) >= 4:
                grp = p2[-2].lower()
                hw = p2[-3].lower()
                nl = name.lower()
                is_gpu = bool(_re.search(r"radeon|geforce|nvidia|arc |gpu", hw)) and not _re.search(r"ryzen|intel core|^amd ryzen", hw)
                is_cpu = bool(_re.search(r"ryzen|intel core|core i\d|xeon|athlon|pentium|cpu", hw)) and not is_gpu
                if grp == "temperatures":
                    if is_cpu and ("cpu" not in f) and _re.search(r"tctl|tdie|cpu package|core max", nl):
                        f["cpu"] = v
                    elif is_gpu and nl == "gpu core":
                        f["gt"] = v
                    elif nl.startswith("composite") and "nt" not in f:
                        f["nt"] = v
                    elif "nt" not in f and _re.search(r"nvme|ssd", hw) and nl == "temperature":
                        f["nt"] = v
                elif grp == "powers" and is_gpu and _re.search(r"gpu package|gpu total|gpu core", nl) and "gp" not in f:
                    f["gp"] = v
                elif grp == "clocks" and is_gpu and nl == "gpu core":
                    f["gc"] = v
                elif grp == "load" and is_gpu:
                    if nl == "gpu core":
                        f["gu"] = v
                    elif nl == "d3d 3d" and "gu" not in f:
                        f["gu"] = v
                    elif "video encode" in nl or "video codec" in nl:
                        f["ge"] = max(f.get("ge", 0.0), v)
                    elif "video decode" in nl:
                        f["gd"] = max(f.get("gd", 0.0), v)
                elif grp == "data" and is_gpu:
                    if nl == "gpu memory used":
                        f["vu"] = v
                    elif nl == "gpu memory total":
                        f["vt"] = v
        for ch in kids:
            walk(ch, p2)

    walk(data, [])
    if not f:
        return False, False
    with _gpu_lock:
        if "cpu" in f:
            _gpu_cache["cpu_temp"] = f"{int(round(f['cpu']))}°C"
        if "gt" in f:
            _gpu_cache["temp"] = f"{int(round(f['gt']))}°C"
        if "nt" in f:
            _gpu_cache["nvme_temp"] = f"{int(round(f['nt']))}°C"
        if "gp" in f:
            _gpu_cache["power"] = f"{int(round(f['gp']))}W"
        if "gc" in f:
            mhz = int(f["gc"])
            _gpu_cache["clk"] = f"{mhz / 1000.0:.2f} GHz" if mhz >= 1000 else f"{mhz} MHz"
        if "gu" in f:
            _gpu_cache["usage"] = f"{max(0, min(100, int(round(f['gu']))))}%"
        if "ge" in f:
            _gpu_cache["enc"] = f"{max(0, min(100, int(round(f['ge']))))}%"
        if "gd" in f:
            _gpu_cache["dec"] = f"{max(0, min(100, int(round(f['gd']))))}%"
        if "vu" in f and "vt" in f and f["vt"] > 0:
            _gpu_cache["vram"] = f"{f['vu'] / 1024.0:.1f}/{round(f['vt'] / 1024.0)}G"
    return True, ("gu" in f)


def _poll_acpi_cpu_temp():
    """Last-resort CPU temp via ACPI thermal zone (needs admin, not on all PCs)."""
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature | Select -First 1).CurrentTemperature"],
            stderr=subprocess.DEVNULL, timeout=3.0,
            creationflags=0x08000000 if IS_WINDOWS else 0,
        ).decode().strip()
        if out:
            with _gpu_lock:
                _gpu_cache["cpu_temp"] = f"{int(float(out) / 10.0 - 273.15)}°C"
            return True
    except Exception:
        pass
    return False


_gpu_poller_started = False


def _ensure_gpu_poller():
    global _gpu_poller_started
    if _gpu_poller_started:
        return
    _gpu_poller_started = True

    def _loop():
        has_nvidia = bool(shutil.which("nvidia-smi"))
        lhm_next_try = 0.0
        pdh_next_try = 0.0
        acpi_tried = False
        while True:
            try:
                now = time.monotonic()
                lhm_ok = False
                lhm_has_gpu = False
                if now >= lhm_next_try:
                    lhm_ok, lhm_has_gpu = _poll_lhm_http()
                    if not lhm_ok:
                        # Back off 20s if LHM web server is not running (avoids Windows TCP refused delay)
                        lhm_next_try = now + 20.0

                nv = False
                if has_nvidia and not lhm_has_gpu:
                    nv = _poll_nvidia_smi()

                # Only fall back to PowerShell PDH/WMI when neither LHM nor nvidia-smi gave GPU stats,
                # and throttle to every 6s so we never hammer Windows CPU with PowerShell cold starts.
                if not lhm_has_gpu and not nv and now >= pdh_next_try:
                    _poll_windows_pdh_and_lhm()
                    pdh_next_try = time.monotonic() + 6.0

                # Try ACPI CPU temp at most once if still missing (usually requires admin)
                if not lhm_ok and not acpi_tried and _gpu_cache["cpu_temp"].startswith("--"):
                    acpi_tried = True
                    _poll_acpi_cpu_temp()
            except Exception:
                pass
            time.sleep(2.5)

    threading.Thread(target=_loop, daemon=True).start()


def read_gpu_stats():
    _ensure_gpu_poller()
    with _gpu_lock:
        return (
            _gpu_cache["usage"],
            _gpu_cache["vram"],
            _gpu_cache["enc"],
            _gpu_cache["dec"],
        )


def read_hwmon_sensors():
    _ensure_gpu_poller()
    with _gpu_lock:
        return (
            _gpu_cache["cpu_temp"],
            _gpu_cache["temp"],
            _gpu_cache["power"],
            _gpu_cache["clk"],
            _gpu_cache["nvme_temp"],
        )


# ---------------------------------------------------------------------------
# 2. Windows Audio Control (Master Volume, Mute, Per-App Mixer, Output Switch)
# ---------------------------------------------------------------------------
def _endpoint_volume_from_device(dev):
    """Compatible pycaw ancien (IMMDevice.Activate) et recent (AudioDevice.EndpointVolume)."""
    from ctypes import cast, POINTER
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import IAudioEndpointVolume
    ev = getattr(dev, "EndpointVolume", None)
    if ev is not None:
        return ev
    iface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
    return cast(iface, POINTER(IAudioEndpointVolume))


def _get_endpoint_volume():
    _com_init()
    from pycaw.pycaw import AudioUtilities
    return _endpoint_volume_from_device(AudioUtilities.GetSpeakers())


def read_volume():
    try:
        vol = _get_endpoint_volume()
        if vol.GetMute():
            return "MUTE"
        pct = int(round(vol.GetMasterVolumeLevelScalar() * 100.0))
        return f"{max(0, min(100, pct))}%"
    except Exception:
        return "--%"


def set_volume_pct(pct):
    try:
        vol = _get_endpoint_volume()
        v = max(0, min(100, int(pct)))
        vol.SetMute(0, None)
        vol.SetMasterVolumeLevelScalar(v / 100.0, None)
        return f"{v}%"
    except Exception:
        return "--%"


def change_volume_delta(delta):
    try:
        vol = _get_endpoint_volume()
        if delta == 0:
            m = vol.GetMute()
            vol.SetMute(0 if m else 1, None)
            return read_volume()
        cur = vol.GetMasterVolumeLevelScalar() * 100.0
        nxt = max(0.0, min(100.0, cur + float(delta)))
        vol.SetMute(0, None)
        vol.SetMasterVolumeLevelScalar(nxt / 100.0, None)
        return f"{int(round(nxt))}%"
    except Exception:
        return "--%"


def toggle_all_audio_mute():
    try:
        vol = _get_endpoint_volume()
        m = vol.GetMute()
        vol.SetMute(0 if m else 1, None)
        return True, ("Audio ON" if m else "Audio MUTE")
    except Exception:
        return False, "pycaw indisponible"


def toggle_all_mic_mute():
    try:
        _com_init()
        from ctypes import cast, POINTER
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
        if hasattr(AudioUtilities, "GetMicrophone"):
            mic = AudioUtilities.GetMicrophone()
        else:
            from pycaw.constants import EDataFlow, ERole
            enum = AudioUtilities.GetDeviceEnumerator()
            mic = enum.GetDefaultAudioEndpoint(EDataFlow.eCapture.value, ERole.eMultimedia.value)
        vol = _endpoint_volume_from_device(mic)
        m = vol.GetMute()
        vol.SetMute(0 if m else 1, None)
        return True, ("Micro ON" if m else "Micro MUTE")
    except Exception:
        return False, "Micro introuvable"


_sinks_cache = {"ts": 0.0, "data": []}


def read_audio_sinks(force=False):
    now = time.monotonic()
    if not force and _sinks_cache["data"] and (now - _sinks_cache["ts"]) < 6.0:
        return list(_sinks_cache["data"])
    sinks = []
    ipad_active = is_ipad_speaker_active()
    try:
        _com_init()
        from pycaw.pycaw import AudioUtilities
        default_dev = AudioUtilities.GetSpeakers()
        default_id = getattr(default_dev, "id", "") or ""
        all_devs = AudioUtilities.GetAllDevices()
        for d in all_devs:
            # DataFlow 0 = eRender (output), State 1 = DEVICE_STATE_ACTIVE
            if getattr(d, "state", None) is not None and int(d.state.value) != 1:
                continue
            dev_id = getattr(d, "id", "")
            # Filter only output (render) endpoints ({0.0.0.00000000} prefix on Windows)
            if not dev_id.startswith("{0.0.0."):
                continue
            name = getattr(d, "FriendlyName", "") or dev_id
            sinks.append({
                "name": dev_id,
                "label": name,
                "active": (not ipad_active) and (dev_id == default_id),
            })
    except Exception:
        pass
    sinks.append({
        "name": "ipad_speaker",
        "label": "iPad 1 (Haut-parleur)",
        "active": ipad_active,
    })
    res = sinks[:6]
    _sinks_cache["ts"] = now
    _sinks_cache["data"] = res
    return list(res)


def set_default_audio_sink(sink_id):
    global _ipad_sink_active
    if not sink_id:
        return
    _sinks_cache["ts"] = 0.0
    if sink_id == "ipad_speaker":
        with _ipad_sink_lock:
            _ipad_sink_active = True
        return
    with _ipad_sink_lock:
        _ipad_sink_active = False
    try:
        _com_init()
        import comtypes
        from comtypes import GUID, COMMETHOD, HRESULT

        class IPolicyConfig(comtypes.IUnknown):
            _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
            _methods_ = [
                COMMETHOD([], HRESULT, "GetMixFormat"),
                COMMETHOD([], HRESULT, "GetDeviceFormat"),
                COMMETHOD([], HRESULT, "ResetDeviceFormat"),
                COMMETHOD([], HRESULT, "SetDeviceFormat"),
                COMMETHOD([], HRESULT, "GetProcessingPeriod"),
                COMMETHOD([], HRESULT, "SetProcessingPeriod"),
                COMMETHOD([], HRESULT, "GetShareMode"),
                COMMETHOD([], HRESULT, "SetShareMode"),
                COMMETHOD([], HRESULT, "GetPropertyValue"),
                COMMETHOD([], HRESULT, "SetPropertyValue"),
                COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], ctypes.c_wchar_p, "wszDeviceId"), (["in"], ctypes.c_int, "eRole")),
                COMMETHOD([], HRESULT, "SetEndpointVisibility"),
            ]

        CLSID_PolicyConfigClient = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")
        pc = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig)
        for role in (0, 1, 2):  # Console, Multimedia, Communications
            pc.SetDefaultEndpoint(sink_id, role)
    except Exception:
        pass


def read_mixer_apps():
    apps = []
    try:
        _com_init()
        from pycaw.pycaw import AudioUtilities
        sessions = AudioUtilities.GetAllSessions()
        seen = set()
        for s in sessions:
            if not s.Process:
                continue
            pid = int(s.Process.pid)
            if pid in seen:
                continue
            seen.add(pid)
            raw_name = s.Process.name() or f"App #{pid}"
            clean = re.sub(r"\.exe$", "", raw_name, flags=re.IGNORECASE)
            if clean.lower() in ("audiodg", "svchost", "system", "idle"):
                continue
            sv = s.SimpleAudioVolume
            vol_pct = int(round(sv.GetMasterVolume() * 100.0))
            muted = bool(sv.GetMute())
            ikey = re.sub(r"[^a-z0-9_.-]+", "_", clean.lower()).strip("_") or "app"
            apps.append({
                "id": pid,
                "name": clean,
                "iconKey": ikey,
                "volume": max(0, min(100, vol_pct)),
                "muted": muted,
                "isMic": False,
            })
    except Exception:
        pass
    return apps[:10]


def set_app_volume(app_id, volume_pct, toggle_mute=False):
    try:
        _com_init()
        from pycaw.pycaw import AudioUtilities
        for s in AudioUtilities.GetAllSessions():
            if s.Process and int(s.Process.pid) == int(app_id):
                sv = s.SimpleAudioVolume
                if toggle_mute:
                    sv.SetMute(0 if sv.GetMute() else 1, None)
                else:
                    v = max(0.0, min(1.0, float(volume_pct) / 100.0))
                    sv.SetMasterVolume(v, None)
                return
    except Exception:
        pass


# ---------------------------------------------------------------------------
# 3. WASAPI Loopback Audio Streamer (PC -> iPad 1 Speakers)
# ---------------------------------------------------------------------------
def _resample_s16le_stereo(raw_bytes, in_rate, in_ch, out_rate=44100):
    """Lightweight pure-Python linear resampler to 44100Hz 16-bit stereo."""
    if not raw_bytes:
        return b""
    if in_rate == out_rate and in_ch == 2:
        return raw_bytes
    n_frames = len(raw_bytes) // (2 * in_ch)
    if n_frames <= 1:
        return b""
    samples = struct.unpack(f"<{n_frames * in_ch}h", raw_bytes[:n_frames * 2 * in_ch])
    out_frames = max(1, int(round(n_frames * out_rate / float(in_rate))))
    ratio = (n_frames - 1) / float(max(1, out_frames - 1)) if out_frames > 1 else 0.0
    out = bytearray(out_frames * 4)
    for i in range(out_frames):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        nxt = min(n_frames - 1, idx + 1)
        l0 = samples[idx * in_ch]
        r0 = samples[idx * in_ch + (1 if in_ch > 1 else 0)]
        l1 = samples[nxt * in_ch]
        r1 = samples[nxt * in_ch + (1 if in_ch > 1 else 0)]
        lv = int(l0 + (l1 - l0) * frac)
        rv = int(r0 + (r1 - r0) * frac)
        struct.pack_into("<hh", out, i * 4, max(-32768, min(32767, lv)), max(-32768, min(32767, rv)))
    return bytes(out)


def ipad_audio_streamer_loop(get_bridge_fn):
    """Streams live 44.1kHz 16-bit stereo PCM via Windows WASAPI Loopback to iPad 1."""
    pa = None
    stream = None
    in_rate = 44100
    in_ch = 2
    pending = b""
    while True:
        try:
            bridge = get_bridge_fn()
            active = bool(bridge and bridge.connected and is_ipad_speaker_active())
            if active:
                if stream is None:
                    import pyaudiowpatch as pyaudio
                    pa = pyaudio.PyAudio()
                    wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
                    def_spk = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
                    loopback = None
                    for lb in pa.get_loopback_device_info_generator():
                        if def_spk["name"] in lb["name"]:
                            loopback = lb
                            break
                    if loopback is None:
                        loopback = next(pa.get_loopback_device_info_generator())
                    in_rate = int(loopback["defaultSampleRate"])
                    in_ch = max(1, min(2, int(loopback["maxInputChannels"])))
                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=in_ch,
                        rate=in_rate,
                        frames_per_buffer=1024,
                        input=True,
                        input_device_index=loopback["index"],
                    )
                    pending = b""
                    print(f"[Audio-iPad-Win] WASAPI Loopback demarre ({in_rate}Hz, {in_ch}ch) -> iPad 1 !", flush=True)
                data = stream.read(1024, exception_on_overflow=False)
                pcm = _resample_s16le_stereo(data, in_rate, in_ch, 44100)
                pending += pcm
                while len(pending) >= 4096:
                    frame = pending[:4096]
                    pending = pending[4096:]
                    if bridge and bridge.connected:
                        bridge.push_audio_pcm(frame)
            else:
                if stream is not None:
                    try:
                        stream.stop_stream()
                        stream.close()
                    except Exception:
                        pass
                    stream = None
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
                    pa = None
                pending = b""
                time.sleep(0.35)
        except Exception:
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
                stream = None
            if pa is not None:
                try:
                    pa.terminate()
                except Exception:
                    pass
                pa = None
            pending = b""
            time.sleep(1.5)


# ---------------------------------------------------------------------------
# 4. Monitor Brightness (All Monitors) & DDC/CI Input Source
# ---------------------------------------------------------------------------
def apply_monitor_vcp(bus, vcp, val):
    """Set monitor brightness (vcp=0x10 across all monitors) or DDC/CI input (vcp=0x60 on primary)."""
    if vcp == 0x10:
        lvl = max(10, min(100, int(val)))
        ok = False
        try:
            import monitorcontrol
            for m in monitorcontrol.get_monitors():
                try:
                    with m:
                        m.set_luminance(lvl)
                        ok = True
                except Exception:
                    pass
        except Exception:
            pass
        # Also try screen_brightness_control for laptop / non-DDC displays
        try:
            import screen_brightness_control as sbc
            sbc.set_brightness(lvl)
            ok = True
        except Exception:
            pass
        return ok
    elif vcp == 0x60:
        try:
            import monitorcontrol
            mons = list(monitorcontrol.get_monitors())
            if mons:
                with mons[0]:
                    mons[0].vcp.set_vcp_feature(0x60, int(val))
                return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------------------
# 5. Power & Keys
# ---------------------------------------------------------------------------
def system_power(action="shutdown"):
    flag = "/r" if action == "reboot" else "/s"
    subprocess.run(
        ["shutdown", flag, "/t", "0"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=0x08000000 if IS_WINDOWS else 0,
    )


def send_hotkey(keys):
    try:
        import pyautogui
        parts = [p.strip().lower() for p in keys.replace("+", " ").split() if p.strip()]
        if len(parts) > 1:
            pyautogui.hotkey(*parts)
        elif parts:
            pyautogui.press(parts[0])
        return True, "Touche: " + keys
    except Exception:
        return False, "Installe pyautogui pour les raccourcis clavier"


# ---------------------------------------------------------------------------
# 6. Windows Clipboard Read / Write (pure ctypes, zero PowerShell overhead)
# ---------------------------------------------------------------------------
def get_clipboard_text():
    CF_UNICODETEXT = 13
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(0):
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        kernel32.GlobalLock.restype = ctypes.c_void_p
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr) or ""
        finally:
            kernel32.GlobalUnlock(h)
    except Exception:
        return ""
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text):
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    if not user32.OpenClipboard(0):
        return False
    try:
        user32.EmptyClipboard()
        data = (text + "\x00").encode("utf-16-le")
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        kernel32.GlobalLock.restype = ctypes.c_void_p
        ptr = kernel32.GlobalLock(h)
        if not ptr:
            kernel32.GlobalFree(h)
            return False
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
        return True
    except Exception:
        return False
    finally:
        user32.CloseClipboard()


def send_paste_shortcut():
    """Simulate Ctrl+V on Windows using user32.keybd_event (zero deps)."""
    try:
        user32 = ctypes.windll.user32
        VK_CONTROL = 0x11
        VK_V = 0x56
        KEYEVENTF_KEYUP = 0x0002
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_V, 0, 0, 0)
        user32.keybd_event(VK_V, 0, KEYEVENTF_KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
        return True
    except Exception:
        return False
