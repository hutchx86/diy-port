#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""Minimal dev-box system monitor for the board running this emulator
(NOT part of the AI Port protocol). Shows CPU/memory/GPU/accelerator usage in
a browser. Stdlib-only (http.server).

Sources (board-specific ones are simply n/a elsewhere):
  CPU:   /proc/stat
  Mem:   /proc/meminfo
  GPU:   /sys/devices/platform/fb000000.gpu/utilisation (RK3588 Mali, 0-100)
  NPU:   /sys/kernel/debug/rknpu/load (RK3588, three cores, needs root)
  Coral: USB ids / /dev/apex_0 -- presence and link speed only; the Edge TPU
         exposes no load counter
  Board: /proc/device-tree/model
"""
import argparse
import base64
import collections
import glob
import html
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
# Shelled out to (not imported) so this stays stdlib-only; also inherits this process's root privileges.
INSTANCE_MANAGER = os.path.join(HERE, "instance_manager.py")
_ORCH_DIR = os.path.join(HERE, "stage6_orchestrator")
if _ORCH_DIR not in sys.path:
    sys.path.insert(0, _ORCH_DIR)
import client as orchestrator_client  # noqa: E402
import config  # noqa: E402
import settings as orchestrator_settings  # noqa: E402

import activity  # noqa: E402
import catalog  # noqa: E402
import envfile  # noqa: E402
import targets  # noqa: E402

GPU_UTIL_PATH = "/sys/devices/platform/fb000000.gpu/utilisation"
NPU_LOAD_PATH = "/sys/kernel/debug/rknpu/load"

_NPU_CORE_RE = re.compile(r"Core\d+:\s*(\d+)%")
BOARD_MODEL_PATH = "/proc/device-tree/model"
_THERMAL_TYPES = {}
# Same ids as detectors/edgetpu.py (not imported: that pulls in numpy).
_CORAL_USB_IDS = {("1a6e", "089a"): False, ("18d1", "9302"): True}  # -> firmware loaded

# Two /proc/stat samples needed for a CPU delta; keep previous across requests.
_prev_cpu_total = None
_prev_cpu_idle = None
# Per-core prev samples, keyed by /proc/stat's "cpuN" label so the core count isn't hardcoded.
_prev_core_total = {}
_prev_core_idle = {}


def _read_file(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _cpu_percent():
    global _prev_cpu_total, _prev_cpu_idle
    line = _read_file("/proc/stat")
    if not line:
        return None
    first_line = line.splitlines()[0]  # aggregate "cpu ..." line, all cores
    fields = [int(x) for x in first_line.split()[1:]]
    idle = fields[3] + fields[4]  # idle + iowait
    total = sum(fields)
    pct = None
    if _prev_cpu_total is not None:
        dt = total - _prev_cpu_total
        di = idle - _prev_cpu_idle
        if dt > 0:
            pct = round(100.0 * (dt - di) / dt, 1)
    _prev_cpu_total, _prev_cpu_idle = total, idle
    return pct


def _cpu_core_percents():
    text = _read_file("/proc/stat")
    if not text:
        return None
    percents = []
    for line in text.splitlines():
        if not line.startswith("cpu") or line[3] not in "0123456789":
            continue
        label, *rest = line.split()
        fields = [int(x) for x in rest]
        idle = fields[3] + fields[4]
        total = sum(fields)
        prev_total = _prev_core_total.get(label)
        prev_idle = _prev_core_idle.get(label)
        pct = None
        if prev_total is not None:
            dt = total - prev_total
            di = idle - prev_idle
            if dt > 0:
                pct = round(100.0 * (dt - di) / dt, 1)
        _prev_core_total[label] = total
        _prev_core_idle[label] = idle
        percents.append(pct)
    return percents or None


def _mem_stats():
    text = _read_file("/proc/meminfo")
    if not text:
        return None, None, None
    values = {}
    for line in text.splitlines():
        parts = line.split(":")
        if len(parts) == 2:
            values[parts[0].strip()] = int(parts[1].strip().split()[0])  # kB
    total_kb = values.get("MemTotal")
    avail_kb = values.get("MemAvailable")
    if total_kb is None or avail_kb is None:
        return None, None, None
    used_kb = total_kb - avail_kb
    pct = round(100.0 * used_kb / total_kb, 1) if total_kb else None
    return round(used_kb / 1024), round(total_kb / 1024), pct  # MB, MB, %


def _gpu_percent():
    text = _read_file(GPU_UTIL_PATH)
    if text is None:
        return None
    try:
        return int(text.strip())
    except ValueError:
        return None


def _npu_percent():
    text = _read_file(NPU_LOAD_PATH)
    if not text:
        return None
    cores = [int(m) for m in _NPU_CORE_RE.findall(text)]
    if not cores:
        return None
    return {"average": round(sum(cores) / len(cores), 1), "cores": cores}


def _coral_status():
    """{"bus", "speed_mbps", "firmware_loaded"} for the first Coral found, or None."""
    for dev in glob.glob("/sys/bus/usb/devices/*"):
        vendor = _read_file(os.path.join(dev, "idVendor"))
        product = _read_file(os.path.join(dev, "idProduct"))
        if vendor is None or product is None:
            continue
        loaded = _CORAL_USB_IDS.get((vendor.strip(), product.strip()))
        if loaded is None:
            continue
        speed = (_read_file(os.path.join(dev, "speed")) or "").strip()
        return {"bus": "usb", "speed_mbps": int(float(speed)) if speed else None,
                "firmware_loaded": loaded}
    if os.path.exists("/dev/apex_0"):
        return {"bus": "pcie", "speed_mbps": None, "firmware_loaded": True}
    return None


def _board_model():
    text = _read_file(BOARD_MODEL_PATH)
    return text.strip("\0\n ") if text else None


def _thermal_zone_paths():
    """{zone type: temp path} for this board; cached because it changes at boot only."""
    global _THERMAL_TYPES
    if not _THERMAL_TYPES:
        zones = {}
        for type_path in glob.glob("/sys/class/thermal/thermal_zone*/type"):
            name = _read_file(type_path)
            if name:
                zones[name] = os.path.join(os.path.dirname(type_path), "temp")
        _THERMAL_TYPES = zones
    return _THERMAL_TYPES


def _temp_c(zone_type):
    path = _thermal_zone_paths().get(zone_type)
    if not path:
        return None
    text = _read_file(path)
    try:
        return round(int(text) / 1000.0, 1) if text is not None else None
    except ValueError:
        return None


def _storage_stats():
    """{total_bytes, used_bytes} for /, or {} when statvfs is unavailable."""
    try:
        st = os.statvfs("/")
    except OSError:
        return {}
    total = st.f_frsize * st.f_blocks
    free = st.f_frsize * st.f_bavail
    return {"total_bytes": total, "used_bytes": total - free}


def collect_stats():
    mem_used_mb, mem_total_mb, mem_pct = _mem_stats()
    return {
        "timestamp": time.time(),
        "cpu_percent": _cpu_percent(),
        "cpu_cores": _cpu_core_percents(),
        "mem_used_mb": mem_used_mb,
        "mem_total_mb": mem_total_mb,
        "mem_percent": mem_pct,
        "gpu_percent": _gpu_percent(),
        "npu": _npu_percent(),
        "coral": _coral_status(),
        "board": _board_model(),
    }


def collect_web_stats():
    """collect_stats() plus the storage and thermal fields the local page shows.

    Kept separate so the orchestrator report keeps its own storage/temperature
    handling and does not silently gain a root-filesystem fallback.
    """
    stats = collect_stats()
    temps = {name: _temp_c(name) for name in _thermal_zone_paths()}
    temps = {name: value for name, value in temps.items() if value is not None}
    stats.update({
        "cpu_temp_c": temps.get("soc-thermal"),
        "gpu_temp_c": temps.get("gpu-thermal"),
        "npu_temp_c": temps.get("npu-thermal"),
        "temp": max(temps.values()) if temps else None,
        "storage": _storage_stats(),
    })
    return stats


# The page polls two endpoints that both need the registry; each lookup is a Python
# subprocess, which is expensive on an Orange Pi Zero. Share one result briefly.
INSTANCES_TTL_S = 3.0
_instances_cache = {"at": 0.0, "value": None}
_instances_lock = threading.Lock()


def _run_list_instances():
    try:
        out = subprocess.run([sys.executable, INSTANCE_MANAGER, "list"],
                              capture_output=True, text=True, timeout=10)
        data = json.loads(out.stdout or "[]")
    except (subprocess.SubprocessError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def list_instances():
    with _instances_lock:
        now = time.monotonic()
        cached = _instances_cache["value"]
        if cached is not None and now - _instances_cache["at"] < INSTANCES_TTL_S:
            return [dict(item) if isinstance(item, dict) else item for item in cached]
        value = _run_list_instances()
        _instances_cache.update(at=time.monotonic(), value=value)
        return [dict(item) if isinstance(item, dict) else item for item in value]


def _invalidate_instances():
    with _instances_lock:
        _instances_cache.update(at=0.0, value=None)


def create_instance(name):
    """Blocks up to ~20s for the DHCP lease; safe because each request runs
    on its own thread."""
    try:
        # "--": a name can never be parsed as an option.
        proc = subprocess.run([sys.executable, INSTANCE_MANAGER, "create", "--", name],
                               capture_output=True, text=True, timeout=35)
    finally:
        _invalidate_instances()
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "unknown error").strip())
    return json.loads(proc.stdout)


def destroy_instance(name):
    try:
        proc = subprocess.run([sys.executable, INSTANCE_MANAGER, "destroy", "--", name],
                               capture_output=True, text=True, timeout=15)
    finally:
        _invalidate_instances()
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "unknown error").strip())


def _load_page():
    """Read the static web UI (webui.html, kept beside this module)."""
    with open(os.path.join(HERE, "webui.html"), encoding="utf-8") as f:
        return f.read()


PAGE_HTML = _load_page()


def _webui_hostname():
    """Board model for the page header, else the configured device hostname."""
    return _board_model() or str(config.load_config().get("hostname") or "diy-port")


# Management is reachable from any client that can reach the port: containers and
# port-forwarded deployments never present a loopback peer. The gates are:
#   - the Host header must be an IP literal, localhost, this machine's name or a name
#     in DIY_WEBUI_ALLOWED_HOSTS (stops DNS rebinding from a web page);
#   - a POST's Origin, when sent, must match its Host (stops cross-site requests);
#   - the CSRF token from the page;
#   - an optional password (DIY_WEBUI_PASSWORD or --password-file, HTTP Basic auth);
#   - the access token (DIY_WEBUI_TOKEN or --token-file, X-UI-Token), needed for every
#     POST and for logs.
# Without a password anyone who can reach the port can read status, so the default bind
# stays loopback-only.
MAX_BODY_BYTES = 64 * 1024
CSRF_MAX_TOKENS = 256
CSRF_TOKENS = collections.OrderedDict()
CSRF_LOCK = threading.Lock()
WEBUI_PASSWORD = os.environ.get("DIY_WEBUI_PASSWORD") or None
UI_TOKEN = ""
TOKEN_FILE_NAME = "webui-token"


def _new_token():
    token = secrets.token_urlsafe(24)
    with CSRF_LOCK:
        CSRF_TOKENS[token] = True
        while len(CSRF_TOKENS) > CSRF_MAX_TOKENS:
            CSRF_TOKENS.popitem(last=False)  # drop the oldest, keep open tabs working
    return token


def _check_token(token):
    with CSRF_LOCK:
        return bool(token) and token in CSRF_TOKENS


def load_ui_token(path):
    """DIY_WEBUI_TOKEN, else the file at `path`, created 0600 when missing.

    An empty result disables every POST and the log endpoint rather than leaving them
    open: the default is no token, so a manual run must opt in with --token-file.
    """
    env = (os.environ.get("DIY_WEBUI_TOKEN") or "").strip()
    if env:
        return env
    if not path:
        return ""
    path = os.path.expanduser(path)
    try:
        with open(path) as f:
            token = f.read().strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    except OSError:
        return ""
    token = secrets.token_urlsafe(24)
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
    except OSError:
        return ""
    return token


def _split_host(value):
    """'host[:port]' or '[v6]:port' -> lowercased host without brackets."""
    value = (value or "").strip().lower()
    if value.startswith("["):
        return value[1:value.find("]")] if "]" in value else value[1:]
    if value.count(":") == 1:
        return value.split(":", 1)[0]
    return value


def _allowed_hostnames():
    names = {"localhost"}
    try:
        name = socket.gethostname().lower()
    except OSError:
        name = ""
    if name:
        names.update({name, name + ".local", name.split(".")[0]})
    extra = os.environ.get("DIY_WEBUI_ALLOWED_HOSTS") or ""
    names.update(h.strip().lower() for h in extra.split(",") if h.strip())
    return names


def host_allowed(host_header):
    """True for an IP literal, localhost, this machine's name or an allowed name.
    A missing Host header (HTTP/1.0) is allowed: browsers always send one."""
    if host_header is None:
        return True
    host = _split_host(host_header)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return host in _allowed_hostnames()


def origin_allowed(origin, host_header):
    """A POST's Origin (when the browser sends one) must name the same host:port."""
    if origin is None:
        return True
    if origin == "null":
        return False
    parts = re.match(r"^[a-z][a-z0-9+.-]*://([^/]+)$", origin.strip().lower())
    return bool(parts) and parts.group(1) == (host_header or "").strip().lower()


def auth_ok(header, password=None):
    password = WEBUI_PASSWORD if password is None else password
    if not password:
        return True
    if not header or not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False
    _, _, given = decoded.partition(":")
    return secrets.compare_digest(given.encode(), password.encode())


def ui_token_ok(header, token=None):
    token = UI_TOKEN if token is None else token
    if not token:
        return False
    return bool(header) and secrets.compare_digest(header.encode(), token.encode())


def _read_runtime(state_dir):
    try:
        with open(os.path.join(state_dir, "runtime.json")) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _runtime_age(runtime):
    """Seconds since the runtime snapshot was written, or None when unparseable."""
    raw = runtime.get("written_at") if isinstance(runtime, dict) else None
    if not isinstance(raw, str):
        return None
    try:
        written = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if written.tzinfo is None:
        written = written.replace(tzinfo=timezone.utc)
    age = (datetime.now(timezone.utc) - written.astimezone(timezone.utc)).total_seconds()
    return max(0.0, age)


def _camera_list(cameras, names=None):
    names = names if isinstance(names, dict) else {}
    out = []
    for device_id in sorted(cameras):
        cam = cameras.get(device_id)
        if not isinstance(cam, dict):
            continue
        name = names.get(orchestrator_client.normalize_mac(device_id))
        out.append({
            "id": device_id,
            "name": name if isinstance(name, str) else "",
            "online": bool(cam.get("online")),
            "fps": cam.get("fps"),
            "inference_ms": cam.get("inference_ms"),
            "frames": cam.get("frames"),
            "analysed": cam.get("analysed"),
            "skipped": cam.get("skipped"),
            "width": cam.get("width"),
            "height": cam.get("height"),
            "codec": cam.get("codec"),
            "last_frame_age": cam.get("last_frame_age"),
            "detections": cam.get("detections") if isinstance(cam.get("detections"), dict) else {},
            "plates_read": cam.get("plates_read"),
            "faces_matched": cam.get("faces_matched"),
        })
    return out


def _camera_totals(cameras):
    types = {}
    plates = 0
    faces = 0
    for cam in cameras or []:
        for name, count in (cam.get("detections") or {}).items():
            types[name] = types.get(name, 0) + int(count or 0)
        plates += int(cam.get("plates_read") or 0)
        faces += int(cam.get("faces_matched") or 0)
    return {"detections": types, "plates_read": plates, "faces_matched": faces}


def _instance_status(inst):
    state_dir = str(inst.get("state_dir") or "")
    runtime = _read_runtime(state_dir) if state_dir else {}
    cameras = runtime.get("cameras") or {}
    if not isinstance(cameras, dict):
        cameras = {}
    online = sum(1 for cam in cameras.values()
                 if isinstance(cam, dict) and cam.get("online"))
    last = orchestrator_settings.read_status(state_dir) if state_dir else {}
    raw_names = last.get("camera_names")
    names = ({orchestrator_client.normalize_mac(k): v for k, v in raw_names.items()
              if isinstance(v, str)} if isinstance(raw_names, dict) else {})
    cfg = config.load_config()
    return {
        "name": inst.get("name"),
        "hostname": str(inst.get("hostname") or cfg.get("hostname") or ""),
        "state_dir": state_dir,
        "mode": inst.get("mode"),
        "running": bool(inst.get("running")),
        "ip": inst.get("ip"),
        "device_id": str(inst.get("device_id") or cfg.get("device_id") or ""),
        "firmware": (config.effective_fw_version(cfg.get("fw_version", ""), state_dir)
                     if state_dir else ""),
        "adopted": config.is_adopted(state_dir) if state_dir else False,
        "console": config.console_host(state_dir) if state_dir else "",
        "cameras": len(cameras),
        "cameras_online": online,
        "camera_list": _camera_list(cameras, names),
        "runtime_age": _runtime_age(runtime),
        "orchestrator": (orchestrator_settings.summary(state_dir, allow_env=False)
                         if state_dir else {}),
        "last": last,
    }


def orchestrator_targets():
    """Every instance the UI can configure, deduplicated by state dir."""
    out = []
    seen = set()
    for inst in list_instances():
        state_dir = os.path.abspath(str(inst.get("state_dir") or ""))
        if not state_dir or state_dir in seen:
            continue
        seen.add(state_dir)
        out.append(_instance_status(inst))
    default = os.path.abspath(config.default_state_dir())
    if default not in seen:
        name = "default"
        used = {item["name"] for item in out}
        while name in used:
            name = "manual"
        out.append(_instance_status({
            "name": name, "state_dir": default, "mode": "default",
            "running": False, "ip": None,
        }))
    return out


def _target_state_dir(name):
    for item in orchestrator_targets():
        if item["name"] == name:
            return item["state_dir"]
    return None


def _target_instance(name):
    for item in orchestrator_targets():
        if item["name"] == name:
            return item
    return None


def _effective_values(env_file, environ=None):
    """Raw file values, with the process environment filling keys the file omits."""
    environ = os.environ if environ is None else environ
    file_values, error = envfile.read(env_file)
    values = {}
    for key in catalog.SETTINGS:
        if key in file_values:
            values[key] = file_values[key]
        else:
            values[key] = environ.get(key, "")
    # The detector lives in aiport.cfg too; show that value when the instance does not
    # override it, so the card matches what the process will actually run.
    cfg = config.load_config()
    if not str(values.get("AIPORT_DETECTOR") or "").strip():
        values["AIPORT_DETECTOR"] = str(cfg.get("detector") or "auto")
    if not str(values.get("AIPORT_MODEL_PATH") or "").strip():
        values["AIPORT_MODEL_PATH"] = str(cfg.get("detector_model") or "")
    return values, file_values, error


def _setting_rows(specs, values, file_values, environ=None):
    environ = os.environ if environ is None else environ
    rows = []
    for spec in specs:
        raw = values.get(spec["key"], "")
        if spec["kind"] == "bool":
            present = catalog.as_bool(raw, bool(spec["default"]))
        else:
            present = bool(str(raw or "").strip())
        rows.append({
            **spec,
            "value": "" if spec["secret"] else str(raw or ""),
            "set": present,
            "from_file": spec["key"] in file_values,
            "from_env": spec["key"] not in file_values and bool(
                environ.get(spec["key"], "").strip()),
        })
    return rows


COUNTER_LABELS = [
    ("detections", "Detections"),
    ("plates", "Plates"),
    ("faces", "Faces"),
    ("enrich", "Enrich"),
    ("stream", "Streams"),
]


def build_status(name, inst, state_dir, environ=None):
    environ = os.environ if environ is None else environ
    unit = "" if inst.get("mode") == "default" else None
    target = targets.detect(state_dir, environ=environ, instance=name, unit=unit)
    values, file_values, env_error = _effective_values(target["env_file"], environ)
    target["error"] = env_error
    modules = catalog.describe_modules(values)
    system = _setting_rows(catalog.SYSTEM, values, file_values, environ)
    events, counters, stages = activity.read(state_dir, limit=40)
    counter_rows = []
    for key, label in COUNTER_LABELS:
        row = counters.get(key) or {}
        if isinstance(row, dict):
            ok, failed = int(row.get("ok", 0)), int(row.get("failed", 0))
        else:
            ok, failed = int(row or 0), 0
        counter_rows.append({"id": key, "label": label, "count": ok, "failed": failed})
    orchestrator = inst.get("orchestrator") or orchestrator_settings.summary(
        state_dir, allow_env=False)
    services = targets.service_rows(state_dir, values, orchestrator=orchestrator,
                                    environ=environ, instance=name, unit=unit)
    cameras = inst.get("camera_list") or []
    return {
        "instance": {
            "name": name,
            "hostname": inst.get("hostname") or _webui_hostname(),
            "device_id": inst.get("device_id"),
            "model": "UVC AI Port",
            "firmware": inst.get("firmware"),
            "adopted": bool(inst.get("adopted")),
            "console": inst.get("console") or "",
            "running": bool(inst.get("running")),
            "mode": inst.get("mode") or "",
            "ip": inst.get("ip") or "",
            "cameras": int(inst.get("cameras") or 0),
            "cameras_online": int(inst.get("cameras_online") or 0),
            "runtime_age": inst.get("runtime_age"),
        },
        "target": target,
        "metrics": collect_web_stats(),
        "cameras": cameras,
        "totals": _camera_totals(cameras),
        "modules": modules,
        "system": system,
        "activity": {
            "counters": counter_rows,
            "events": events,
            "stages": stages,
            "labels": [{"id": key, "label": label} for key, label in COUNTER_LABELS],
        },
        "services": services,
        "orchestrator": {
            **orchestrator,
            "last": inst.get("last") or orchestrator_settings.read_status(state_dir),
        },
    }


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass  # polled every second, not worth logging

    def _headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'self'")

    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self._headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self._headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _deny(self, status, message, extra_headers=()):
        body = json.dumps({"error": message}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for key, value in extra_headers:
            self.send_header(key, value)
        self._headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _gate(self):
        """Host and password checks shared by every request; True when it may proceed."""
        if not host_allowed(self.headers.get("Host")):
            self._deny(421, "host not allowed; add it to DIY_WEBUI_ALLOWED_HOSTS")
            return False
        if not auth_ok(self.headers.get("Authorization")):
            self._deny(401, "authentication required",
                       [("WWW-Authenticate", 'Basic realm="diy-port", charset="UTF-8"')])
            return False
        return True

    def _require_ui_token(self):
        """Gate for every POST and for logs. No configured token disables them."""
        if not UI_TOKEN:
            self._deny(503, "no access token configured; set DIY_WEBUI_TOKEN or "
                            "--token-file to enable changes and logs")
            return False
        if not ui_token_ok(self.headers.get("X-UI-Token", "")):
            self._deny(401, "access token required")
            return False
        return True

    def _read_json(self):
        """(payload, error). Keeps the body cap and object shape checks in one place."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            return None, "invalid Content-Length"
        if length < 0 or length > MAX_BODY_BYTES:
            return None, "request body too large"
        raw = self.rfile.read(length) if length else b"{}"
        if not raw:
            return {}, ""
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            return None, "invalid JSON"
        if not isinstance(payload, dict):
            return None, "invalid payload"
        return payload, ""

    def do_GET(self):
        if not self._gate():
            return
        parsed = urlsplit(self.path)
        path = parsed.path
        if path in ("/", "/index.html"):
            page = (PAGE_HTML.replace("{{CSRF}}", _new_token())
                    .replace("{{HOSTNAME}}", html.escape(_webui_hostname())))
            self._send_html(page.encode())
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Type", "image/x-icon")
            self.end_headers()
            return
        if path == "/api/stats":
            self._send_json(collect_web_stats())
            return
        if path == "/api/status":
            query = parse_qs(parsed.query)
            name = (query.get("instance") or [""])[0]
            inst = _target_instance(name)
            if not inst:
                self._send_json({"error": "unknown instance"}, status=404)
                return
            try:
                body = build_status(name, inst, inst["state_dir"])
            except Exception as e:  # noqa: BLE001 - one broken probe must not kill the page
                self._send_json({"error": f"status unavailable: {e}"}, status=500)
                return
            self._send_json(body)
            return
        if path == "/api/instances":
            # Hide physical-mode instances (permanent, systemd-managed): no misleading "Tear down" button.
            self._send_json([i for i in list_instances() if i.get("mode") != "physical"])
            return
        if path == "/api/orchestrator":
            # The browser needs the status, not local state paths or addresses.
            self._send_json([
                {k: v for k, v in item.items() if k not in ("state_dir", "ip")}
                for item in orchestrator_targets()
            ])
            return
        if path == "/api/logs":
            if not self._require_ui_token():
                return
            query = parse_qs(parsed.query)
            name = (query.get("instance") or [""])[0]
            inst = _target_instance(name)
            if not inst:
                self._send_json({"error": "unknown instance"}, status=404)
                return
            log_name = (query.get("name") or ["instance"])[0]
            try:
                lines = int((query.get("lines") or ["120"])[0])
            except ValueError:
                lines = 120
            self._send_json(targets.logs(inst["state_dir"], log_name, lines,
                                         instance=name,
                                         unit="" if inst.get("mode") == "default" else None))
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        if not self._gate():
            return
        if not origin_allowed(self.headers.get("Origin"), self.headers.get("Host")):
            self._send_json({"error": "cross-origin request refused"}, status=403)
            return
        if not _check_token(self.headers.get("X-CSRF-Token", "")):
            self._send_json({"error": "invalid CSRF token"}, status=403)
            return
        # Every POST changes something, so all of them need the access token. The CSRF
        # token alone is no gate: anyone who can load the page has one.
        if not self._require_ui_token():
            return
        path = urlsplit(self.path).path
        payload, error = self._read_json()
        if error:
            self._send_json({"error": error}, status=400)
            return
        try:
            if path in ("/api/env", "/api/restart", "/api/test", "/api/activity/clear"):
                name = str(payload.get("instance") or "")
                inst = _target_instance(name)
                if not inst:
                    self._send_json({"error": "unknown instance"}, status=404)
                    return
                state_dir = inst["state_dir"]
                unit = "" if inst.get("mode") == "default" else None
                if path == "/api/env":
                    target = targets.detect(state_dir, instance=name, unit=unit)
                    if not target["env_writable"]:
                        self._send_json({"error": target["note"]}, status=409)
                        return
                    values = payload.get("values")
                    if values is None:
                        values = {}
                    changed, backup = envfile.write(target["env_file"], values)
                    out = {"ok": True, "changed": changed, "backup": backup}
                    if payload.get("restart") and changed:
                        out["restart"] = targets.restart(state_dir, instance=name, unit=unit)
                    self._send_json(out)
                    return
                if path == "/api/restart":
                    self._send_json({"ok": True, "restart": targets.restart(
                        state_dir, instance=name, unit=unit)})
                    return
                if path == "/api/activity/clear":
                    activity.clear(state_dir)
                    self._send_json({"ok": True})
                    return
                kind = str(payload.get("kind") or "").strip()
                value = str(payload.get("value") or "").strip()
                if kind in ("endpoint", "orchestrator"):
                    self._send_json(targets.test_endpoint(value))
                elif kind == "path":
                    self._send_json(targets.test_path(value))
                else:
                    self._send_json({"error": "unknown test"}, status=400)
                return
            if path in ("/api/instances/create", "/api/instances/destroy"):
                name = str(payload.get("name", "")).strip()
                if not name:
                    raise ValueError("name is required")
                if path == "/api/instances/create":
                    result = create_instance(name)
                else:
                    destroy_instance(name)
                    result = {"ok": True}
                self._send_json(result)
                return

            parts = [unquote(p) for p in path.strip("/").split("/")]
            if len(parts) not in (3, 4) or parts[:2] != ["api", "orchestrator"]:
                self.send_response(404)
                self.end_headers()
                return
            name = parts[2]
            state_dir = _target_state_dir(name)
            if not state_dir:
                self._send_json({"error": "unknown instance"}, status=404)
                return
            if len(parts) == 4:
                if parts[3] == "retry":
                    orchestrator_settings.request_retry(state_dir)
                    self._send_json({"ok": True})
                    return
                if parts[3] != "clear":
                    self.send_response(404)
                    self.end_headers()
                    return
                orchestrator_settings.clear(state_dir)
                self._send_json({"ok": True, "summary": orchestrator_settings.summary(
                    state_dir, allow_env=False)})
                return
            _, err = orchestrator_settings.save(
                state_dir,
                endpoint=payload.get("endpoint", ""),
                report_key=payload.get("report_key", ""),
                control_key=payload.get("control_key", ""),
                interval=payload.get("interval", orchestrator_settings.DEFAULT_INTERVAL),
                ca=payload.get("ca", ""),
                clear_control_key=bool(payload.get("clear_control_key")),
                allow_env=False,
            )
            summary = orchestrator_settings.summary(state_dir, allow_env=False)
            if err:
                self._send_json({"error": err, "summary": summary}, status=400)
                return
            self._send_json({"ok": True, "summary": summary})
        except envfile.EnvError as e:
            self._send_json({"error": str(e)}, status=400)
        except Exception as e:
            self._send_json({"error": str(e)}, status=400)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind-ip", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument("--password-file", default=None,
                        help="require HTTP Basic auth with the password in this file "
                             "(else DIY_WEBUI_PASSWORD; any user name)")
    parser.add_argument("--token-file", default=os.environ.get("DIY_WEBUI_TOKEN_FILE"),
                        help="access token file for all changes and for logs "
                             "(else DIY_WEBUI_TOKEN). Missing token disables those.")
    args = parser.parse_args()
    global WEBUI_PASSWORD, UI_TOKEN
    if args.password_file:
        with open(args.password_file, encoding="utf-8") as f:
            WEBUI_PASSWORD = f.read().strip() or None
    UI_TOKEN = load_ui_token(args.token_file)
    if not WEBUI_PASSWORD and args.bind_ip not in ("127.0.0.1", "::1", "localhost"):
        print("warning: no web UI password set; anyone who can reach "
              f"{args.bind_ip}:{args.port} can read status",
              file=sys.stderr)
    if not UI_TOKEN:
        print("warning: no access token; set DIY_WEBUI_TOKEN or --token-file to enable "
              "changes (settings, instances, restarts) and logs", file=sys.stderr)
    server = ThreadingHTTPServer((args.bind_ip, args.port), Handler)
    print(f"sysinfo server listening on {args.bind_ip}:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
