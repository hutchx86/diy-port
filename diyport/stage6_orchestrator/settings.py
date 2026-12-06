# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""File-backed orchestrator settings for diy-port.

The local web UI writes orchestrator.json in the instance state directory
(mode 0600). A saved file takes precedence over DIY_ORCHESTRATOR_* from the
environment, so the UI can change the endpoint and keys without a restart. The
reporter reloads this file every cycle.
"""
import json
import os
from datetime import datetime, timezone

import config
import client

SCHEMA = "diy.port.orchestrator/v1"
SETTINGS_FILE = "orchestrator.json"
STATUS_FILE = "orchestrator-status.json"
RETRY_FILE = "orchestrator-retry"
DEFAULT_INTERVAL = 30


def settings_path(state_dir):
    return os.path.join(state_dir, SETTINGS_FILE)


def status_path(state_dir):
    return os.path.join(state_dir, STATUS_FILE)


def retry_path(state_dir):
    return os.path.join(state_dir, RETRY_FILE)


def request_retry(state_dir):
    """Ask a running reporter to post immediately. The reporter consumes this
    file within a second; it holds no secret and a stale one only causes a
    single early report."""
    with open(retry_path(state_dir), "w"):
        pass


def _origin(url):
    """scheme://host:port, the unit a saved key is bound to."""
    parts = client.parse.urlsplit(url or "")
    try:
        port = parts.port
    except ValueError:
        port = None
    return (parts.scheme.lower(), (parts.hostname or "").lower(), port)


def _normalize(endpoint, report_key, control_key, interval, ca, commands=None):
    endpoint = (endpoint or "").strip()
    if not endpoint:
        raise ValueError("endpoint is required")
    client.validate_url(endpoint)
    report_key = (report_key or "").strip()
    if not report_key:
        raise ValueError("report key is required")
    if not report_key.startswith("diyo_"):
        raise ValueError("report key does not look like a diyo_ key")
    control_key = (control_key or "").strip()
    if control_key and not control_key.startswith("diyo_"):
        raise ValueError("control key does not look like a diyo_ key")
    if interval in (None, ""):
        interval = DEFAULT_INTERVAL
    try:
        interval = int(interval)
    except (TypeError, ValueError) as e:
        raise ValueError("interval must be a positive integer") from e
    if interval <= 0:
        raise ValueError("interval must be positive")
    return {
        "endpoint": endpoint,
        "report_key": report_key,
        "control_key": control_key,
        "interval": interval,
        "ca": (ca or "").strip(),
        "commands_url": client.commands_url(endpoint, commands),
    }


def load(state_dir, allow_env=True):
    """Return (config, error). config is None when nothing is configured."""
    path = settings_path(state_dir)
    if os.path.exists(path):
        try:
            with open(path) as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            return None, f"saved configuration is unreadable: {e}"
        if not isinstance(raw, dict):
            return None, "saved configuration is not an object"
        try:
            cfg = _normalize(raw.get("endpoint"), raw.get("report_key"),
                             raw.get("control_key"), raw.get("interval"), raw.get("ca"))
        except ValueError as e:
            return None, f"saved configuration: {e}"
        cfg["source"] = "file"
        return cfg, ""

    if not allow_env:
        return None, ""
    try:
        env = client.report_config_from_env()
    except ValueError as e:
        return None, f"environment configuration: {e}"
    if env is None:
        return None, ""
    try:
        control_key = client.control_key_from_env()
    except ValueError as e:
        return None, str(e)
    try:
        cfg = _normalize(env["endpoint"], env["key"], control_key, env["interval"], env["ca"],
                         os.environ.get("DIY_ORCHESTRATOR_COMMANDS_ENDPOINT"))
    except ValueError as e:
        return None, f"environment configuration: {e}"
    cfg["source"] = "environment"
    return cfg, ""


def save(state_dir, *, endpoint, report_key=None, control_key=None,
         interval=None, ca=None, clear_control_key=False, allow_env=True):
    """Save the UI form. Empty key fields keep the effective existing key, but only
    while the endpoint stays on the same scheme/host/port: a saved key is never
    sent to a host it was not entered for."""
    current, _ = load(state_dir, allow_env=allow_env)
    if current and _origin((endpoint or "").strip()) != _origin(current.get("endpoint")):
        if not (report_key or "").strip():
            return None, "the orchestrator host changed: enter the report key again"
        if (current.get("control_key") and not (control_key or "").strip()
                and not clear_control_key):
            return None, ("the orchestrator host changed: enter the control key again "
                          "or clear it")
    try:
        cfg = _normalize(
            endpoint,
            report_key or (current or {}).get("report_key"),
            "" if clear_control_key else (control_key or (current or {}).get("control_key")),
            interval,
            ca,
        )
    except ValueError as e:
        return None, str(e)
    if cfg["ca"] and not os.path.isfile(cfg["ca"]):
        return None, "CA bundle path does not exist"
    raw = {
        "schema": SCHEMA,
        "endpoint": cfg["endpoint"],
        "report_key": cfg["report_key"],
        "control_key": cfg["control_key"],
        "interval": cfg["interval"],
        "ca": cfg["ca"],
    }
    path = settings_path(state_dir)
    config.atomic_write_json(path, raw)
    cfg["source"] = "file"
    return cfg, ""


def clear(state_dir):
    try:
        os.remove(settings_path(state_dir))
    except FileNotFoundError:
        pass


def summary(state_dir, allow_env=True):
    """UI-safe settings: no key values, only whether each key is set."""
    cfg, err = load(state_dir, allow_env=allow_env)
    return {
        "endpoint": (cfg or {}).get("endpoint", ""),
        "interval": (cfg or {}).get("interval", DEFAULT_INTERVAL),
        "ca": (cfg or {}).get("ca", ""),
        "source": (cfg or {}).get("source", ""),
        "report_key_set": bool((cfg or {}).get("report_key")),
        "control_key_set": bool((cfg or {}).get("control_key")),
        "error": err,
    }


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def read_status(state_dir):
    try:
        with open(status_path(state_dir)) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_status(state_dir, **fields):
    """Merge non-secret reporter status. Never pass a key here."""
    current = read_status(state_dir)
    current.update(fields)
    current["written_at"] = _now()
    config.atomic_write_json(status_path(state_dir), current)
