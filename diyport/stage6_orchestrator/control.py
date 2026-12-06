# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""Execute orchestrator commands for diy-port.

The actions that restart or destroy the current instance kill this process, so
their success result is posted *before* the action runs, matching host.reboot.
The command ID and result are written to <state-dir>/orchestrator-commands.json
first, so a redelivery -- also one after the restart that the action caused --
posts the same result without repeating the action.
"""
import json
import logging
import math
import os
import random
import time
from datetime import datetime, timezone

import client
import catalog
import config
import envfile
import instance_manager
import payload
import settings
import sysinfo_server
import targets

log = logging.getLogger("orchestrator")

CAPABILITIES = [
    "instance.create", "instance.restart", "instance.model",
    "instance.destroy", "instance.list", "settings.set_interval",
    "settings.get", "settings.set", "settings.restart",
    "orchestrator.retry",
]

# The two catalogue identities Protect recognizes. The name is never part of
# this: Protect owns the device name and pushes renames through ChangeDeviceSettings.
MODEL_PROFILES = {
    "AI Port": {
        "sysid": "0xa5f1",
        "platform": "UVC AI Port",
        "discovery_platform": "UP-AI-Port",
        "fw_version": "5.1.12.67",
        "discovery_fw_version": "aiport4G.mt8390.v5.1.12.67.emu.260904.0000",
    },
    "AI Port X": {
        "sysid": "0xa5f5",
        "platform": "UP AI PORT X",
        "discovery_platform": "UP-AI-Port",
        "fw_version": "5.4.1",
        "discovery_fw_version": "aiportX.qcs8550.v5.4.1.emu.261103.0000",
    },
}

OUTCOMES_FILE = "orchestrator-commands.json"
OUTCOMES_KEEP = 64


def _jitter(seconds):
    return max(1.0, seconds * random.uniform(0.8, 1.2))


def _current_instance(state_dir):
    try:
        instances = instance_manager.list_instances()
    except Exception as e:  # noqa: BLE001 - the registry must not crash the loop
        log.warning("instance registry unavailable: %s", e)
        return None
    target = os.path.abspath(state_dir)
    for inst in instances:
        if os.path.abspath(str(inst.get("state_dir") or "")) == target:
            return inst.get("name")
    return None


def _camera_count(state_dir):
    """Number of known cameras, or None when the runtime snapshot is not trustworthy."""
    try:
        with open(os.path.join(state_dir, "runtime.json")) as f:
            runtime = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not payload.runtime_fresh(runtime, datetime.now(timezone.utc)):
        return None
    cameras = runtime.get("cameras")
    return len(cameras) if isinstance(cameras, dict) else None


def _settings_snapshot(state_dir, instance=None):
    """The catalog and current values the local console shows, in one payload."""
    unit = "" if instance == "default" else None
    target = targets.detect(state_dir, instance=instance, unit=unit)
    values, file_values, error = sysinfo_server._effective_values(target["env_file"])
    system = sysinfo_server._setting_rows(catalog.SYSTEM, values, file_values)
    pending = sorted(
        key for key, value in file_values.items()
        if key in catalog.SETTINGS and str(value) != str(os.environ.get(key, ""))
    )
    target["error"] = error
    target["pending"] = len(pending)
    target["pending_keys"] = pending[:40]
    return {
        "modules": catalog.describe_modules(values),
        "system": system,
        "target": target,
        "pending": len(pending),
        "pending_keys": pending[:40],
    }


def _failed(error):
    return "failed", None, error, None


def _without_blank_secrets(values):
    """A blank secret means keep the stored value, matching the local console."""
    return {
        key: value for key, value in values.items()
        if not (catalog.SETTINGS.get(key, {}).get("secret") and str(value) == "")
    }


def _interval_seconds(params):
    raw = params.get("seconds")
    if isinstance(raw, bool):
        return None, "seconds must be an integer"
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, "seconds must be an integer"
    if not math.isfinite(value) or value != int(value):
        return None, "seconds must be an integer"
    seconds = int(value)
    if not 1 <= seconds <= 86400:
        return None, "seconds must be between 1 and 86400"
    return seconds, ""


class Runner:
    """Dispatch one command, recording its outcome for redelivery."""

    def __init__(self, state_dir, wake=None):
        self.state_dir = state_dir
        # wake cuts the reporter's backoff short when the orchestrator asks
        # for an immediate retry. None keeps the loop on its normal cadence.
        self.wake = wake
        self.outcomes = self._load_outcomes()

    def _outcomes_path(self):
        return os.path.join(self.state_dir, OUTCOMES_FILE)

    def _load_outcomes(self):
        try:
            with open(self._outcomes_path()) as f:
                raw = json.load(f)
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out = {}
        for cid, entry in raw.items():
            if isinstance(entry, list) and len(entry) == 3:
                out[str(cid)] = tuple(entry)
        return out

    def _record(self, cid, outcome):
        """Persist an ID/status before and after execution; keep the newest only."""
        updated = dict(self.outcomes)
        updated[cid] = outcome
        while len(updated) > OUTCOMES_KEEP:
            updated.pop(next(iter(updated)))
        try:
            config.atomic_write_json(self._outcomes_path(),
                                     {k: list(v) for k, v in updated.items()})
        except (OSError, TypeError, ValueError) as e:
            log.warning("control: cannot persist the outcome of %s: %s", cid, e)
            return False
        self.outcomes = updated
        return True

    def handle(self, command, post):
        if not isinstance(command, dict):
            log.warning("control: command is not an object; ignoring")
            return
        cid = str(command.get("id") or "")
        if not cid:
            log.warning("control: command without an id; ignoring")
            return
        if cid in self.outcomes:
            status, result, error = self.outcomes[cid]
            if status == "running":
                post(cid, "failed", None, "result_unknown: command was started before the agent restarted")
            else:
                post(cid, status, result, error)
            return

        if not self._record(cid, ("running", None, "")):
            post(cid, "failed", None, "state_not_writable: cannot persist the command")
            return
        try:
            status, result, error, after = self.dispatch(command)
        except Exception as e:  # noqa: BLE001 - answer the command instead of looping on it
            log.error("control: command %s raised: %s", cid, e)
            status, result, error, after = _failed(f"internal error: {e}")
        self._record(cid, (status, result, error))
        try:
            post(cid, status, result, error)
        except Exception as e:  # noqa: BLE001 - the action may still need to run
            log.warning("control: result post for %s failed: %s", cid, e)
        if after is not None:
            try:
                after()
            except Exception as e:  # noqa: BLE001 - the result is already recorded
                log.error("control: deferred action for %s failed: %s", cid, e)

    def dispatch(self, command):
        action = command.get("action")
        params = command.get("params") or {}
        if not isinstance(params, dict):
            return _failed("invalid params")

        if action == "orchestrator.retry":
            if self.wake is not None:
                self.wake.set()
            return "succeeded", {"retry": True}, "", None

        name = str(params.get("name") or "").strip()

        if action == "instance.list":
            try:
                return "succeeded", {"instances": instance_manager.list_instances()}, "", None
            except Exception as e:  # noqa: BLE001
                return _failed(str(e))

        if action == "instance.create":
            if not name:
                return _failed("name is required")
            try:
                data = instance_manager.create_instance(
                    name, parent_iface=params.get("iface") or None,
                    mac=params.get("mac") or None)
            except Exception as e:  # noqa: BLE001 - the manager raises InstanceError
                return _failed(str(e))
            return "succeeded", {
                "name": name,
                "created": True,
                "ip": data.get("ip"),
                "warnings": [
                    "the new instance is not enrolled in diy-orchestrator; "
                    "create a separate project and key for it",
                ],
            }, "", None

        if action == "settings.set_interval":
            seconds, err = _interval_seconds(params)
            if err:
                return _failed(err)
            current_cfg, load_err = settings.load(self.state_dir, allow_env=False)
            if load_err or not current_cfg:
                return _failed(load_err or "no reporter configuration")
            cfg, save_err = settings.save(
                self.state_dir,
                endpoint=current_cfg["endpoint"],
                report_key=current_cfg["report_key"],
                control_key=current_cfg["control_key"],
                interval=seconds,
                ca=current_cfg["ca"],
                allow_env=False,
            )
            if save_err:
                return _failed(save_err)
            return "succeeded", {"interval": cfg["interval"]}, "", None

        if action in ("settings.get", "settings.set", "settings.restart"):
            current = _current_instance(self.state_dir)
            if action == "settings.get":
                try:
                    snap = _settings_snapshot(self.state_dir, current)
                except Exception as e:  # noqa: BLE001 - answer the command
                    return _failed(f"settings unavailable: {e}")
                return "succeeded", {"settings": snap}, "", None
            if action == "settings.restart":
                return "succeeded", {"restart_requested": True}, "", (
                    lambda: targets.restart(self.state_dir, instance=current))
            raw = params.get("values")
            if isinstance(raw, str):
                try:
                    values = json.loads(raw)
                except ValueError:
                    return _failed("values must be a JSON object")
            elif isinstance(raw, dict):
                values = raw
            else:
                return _failed("values must be a JSON object")
            if not isinstance(values, dict):
                return _failed("values must be a JSON object")
            values = _without_blank_secrets(values)
            try:
                target = targets.detect(self.state_dir, instance=current,
                                        unit="" if current == "default" else None)
            except Exception as e:  # noqa: BLE001
                return _failed(f"settings target unavailable: {e}")
            if not target["env_writable"]:
                return _failed(target["note"])
            try:
                changed, backup = envfile.write(target["env_file"], values)
            except envfile.EnvError as e:
                return _failed(str(e))
            except OSError as e:
                return _failed(f"cannot write the settings file: {e}")
            restart = bool(params.get("restart"))
            after = None
            if restart and changed:
                after = lambda: targets.restart(self.state_dir, instance=current)
            result = {"changed": changed, "backup": backup,
                      "restart_requested": bool(restart and changed)}
            try:
                result["settings"] = _settings_snapshot(self.state_dir, current)
            except Exception as e:  # noqa: BLE001 - the write already succeeded
                log.warning("control: cannot build the settings snapshot: %s", e)
            return "succeeded", result, "", after

        current = _current_instance(self.state_dir)
        if not current:
            return _failed("not_managed: this instance is not in the instance registry")
        if not name:
            return _failed("name is required")
        if name != current:
            return _failed(f"wrong_instance: this key belongs to {current!r}")

        if action == "instance.restart":
            return "succeeded", {"name": name, "restarted": True}, "", (
                lambda: instance_manager.refresh_instance(name))

        if action == "instance.model":
            model = str(params.get("model") or "").strip()
            profile = MODEL_PROFILES.get(model)
            if not profile:
                return _failed("model must be AI Port or AI Port X")
            cameras = _camera_count(self.state_dir)
            if cameras is None:
                return _failed("precondition_failed: camera state unavailable")
            if cameras:
                return _failed("precondition_failed: unpair all cameras to switch model")
            try:
                target = targets.detect(self.state_dir, instance=current,
                                        unit="" if current == "default" else None)
            except Exception as e:  # noqa: BLE001
                return _failed(f"settings target unavailable: {e}")
            if not target["env_writable"]:
                return _failed(target["note"])
            try:
                changed, backup = envfile.write_identity(target["env_file"], {
                    "AIPORT_SYSID": profile["sysid"],
                    "AIPORT_PLATFORM": profile["platform"],
                    "AIPORT_DISCOVERY_PLATFORM": profile["discovery_platform"],
                    "AIPORT_FW_VERSION": profile["fw_version"],
                    "AIPORT_DISCOVERY_FW_VERSION": profile["discovery_fw_version"],
                })
                config.pin_fw_version(self.state_dir, profile["fw_version"])
            except (envfile.EnvError, OSError) as e:
                return _failed(f"cannot write the model identity: {e}")
            return "succeeded", {
                "name": name, "model": model, "sysid": profile["sysid"],
                "platform": profile["platform"], "changed": changed,
                "backup": backup, "restart_requested": True,
            }, "", (lambda: targets.restart(self.state_dir, instance=current))

        if action == "instance.destroy":
            confirm = str(params.get("confirm_name") or "")
            if confirm != name:
                return _failed("confirm_name must match the instance name")
            return "succeeded", {"name": name, "destroyed": True}, "", (
                lambda: instance_manager.destroy_instance(name, keep_state=True))

        return _failed(f"unsupported_action: {action}")


def run_loop(load_config, runner, stop, interval=5,
             timeout=client.DEFAULT_TIMEOUT, urlopen=None):
    """Poll until stop is set, reloading settings each cycle."""
    urlopen = urlopen or client.urlopen
    backoff = interval

    while not stop.is_set():
        try:
            cfg, err = load_config()
        except Exception as e:  # noqa: BLE001 - a bad setting must not kill the loop
            cfg, err = None, f"settings unavailable: {e}"
        if err:
            log.warning("control: %s", err)
            stop.wait(interval)
            continue
        if not cfg or not cfg.get("control_key"):
            stop.wait(interval)
            continue

        def post(cid, status, result=None, error_text=None):
            client.post_result(cfg["commands_url"], cfg["control_key"], cid, status,
                               result, error_text, ca_file=cfg.get("ca"),
                               timeout=timeout, urlopen=urlopen)

        poll_url = cfg["commands_url"]
        poll_url += ("&" if "?" in poll_url else "?") + "wait=25s"
        try:
            command = client.get_command(poll_url, cfg["control_key"],
                                         ca_file=cfg.get("ca"),
                                         timeout=max(timeout, 30),
                                         urlopen=urlopen)
        except client.Unauthorized:
            log.warning("control: unauthorized; check the control key")
            stop.wait(300)
            continue
        except client.RateLimited as e:
            stop.wait(e.retry_after or interval)
            continue
        except client.IntegrationUnavailable as e:
            # The control poll is the only channel the orchestrator has to wake
            # this agent, so its backoff stays short even when the reporter
            # is waiting out a long one.
            wait = e.retry_after or 60
            log.warning("control: integration not loaded; retrying in %ss", wait)
            stop.wait(wait)
            continue
        except client.UnknownIntegration:
            log.warning("control: integration is not installed; retrying in 60s")
            stop.wait(60)
            continue
        except client.OrchestratorError as e:
            log.warning("control: poll: %s", e)
            stop.wait(_jitter(backoff))
            backoff = min(backoff * 2, 60)
            continue
        except Exception as e:  # noqa: BLE001 - network/TLS errors
            log.warning("control: poll: %s", e)
            stop.wait(_jitter(backoff))
            backoff = min(backoff * 2, 60)
            continue

        backoff = interval
        if command is None:
            stop.wait(1)
            continue
        try:
            runner.handle(command, post)
        except Exception as e:  # noqa: BLE001 - keep the loop alive
            cid = command.get("id") if isinstance(command, dict) else None
            log.error("control: command %s failed: %s", cid, e)
        stop.wait(1)
