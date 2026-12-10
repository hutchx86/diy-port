#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""Report a diy-port instance to diy-orchestrator and run its control loop.

Started by run_all.py as a separate process. Settings come from
<state-dir>/orchestrator.json (written by the local web UI) or
DIY_ORCHESTRATOR_* in the environment; the file is reloaded every cycle.
Keys are never logged.
"""
import argparse
import glob
import json
import logging
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _path in (_ROOT, _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import config  # noqa: E402
import client  # noqa: E402
import control  # noqa: E402
import payload  # noqa: E402
import settings  # noqa: E402
import sysinfo_server  # noqa: E402

log = logging.getLogger("orchestrator")


def _now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def read_runtime(state_dir):
    try:
        with open(os.path.join(state_dir, "runtime.json")) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _storage(state_dir):
    try:
        st = os.statvfs(state_dir)
    except OSError:
        return None
    # Same formula as the local web UI (sysinfo_server._storage_stats): total - available.
    total = st.f_blocks * st.f_frsize
    used = total - st.f_bavail * st.f_frsize
    return {"total_bytes": total, "used_bytes": used}


def _temperature():
    best = None
    for path in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            with open(path) as f:
                value = int(f.read().strip()) / 1000.0
        except (OSError, ValueError):
            continue
        best = value if best is None else max(best, value)
    return best


def _host_metrics(state_dir):
    host = sysinfo_server.collect_stats()
    storage = _storage(state_dir)
    if storage:
        host["storage"] = storage
    temp = _temperature()
    if temp is not None:
        host["temp"] = temp
    return host


def _identity(cfg, args, state_dir):
    device_id = (args.device_id or cfg.get("device_id") or "").strip()
    name = config.device_name(state_dir, args.hostname or cfg.get("hostname"))
    address = "" if not args.bind_ip or args.bind_ip == "0.0.0.0" else args.bind_ip
    return {
        "id": device_id or name,
        "name": name,
        "address": address,
        "version": config.effective_fw_version(cfg["fw_version"], state_dir),
        "model": cfg.get("platform") or payload.MODEL,
    }


def _post_cfg(cfg):
    return {"endpoint": cfg["endpoint"], "key": cfg["report_key"], "ca": cfg.get("ca")}


def _outage_summary(status, now):
    if not status.get("outage_active"):
        return None
    return {
        "start": status.get("outage_start") or now,
        "end": now,
        "failures": int(status.get("outage_failures") or 0),
        "last_error": str(status.get("outage_last_error") or "")[:300],
        "restarted": bool(status.get("outage_restarted")),
    }


def _outage_failure_fields(status, err):
    """Status fields that record one more failed transport attempt."""
    fields = {
        "outage_active": True,
        "outage_failures": int(status.get("outage_failures") or 0) + 1,
        "outage_last_error": str(err)[:300],
    }
    if not status.get("outage_active"):
        fields["outage_start"] = _now()
        fields["outage_restarted"] = False
    return fields


OUTAGE_CLEARED = {
    "outage_active": False,
    "outage_start": "",
    "outage_failures": 0,
    "outage_last_error": "",
    "outage_restarted": False,
}



SAMPLE_INTERVAL = 5.0


class _SampleBuffer:
    """Readings collected independently of the report POST."""

    def __init__(self, limit=480):
        self.limit = limit
        self.samples = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.thread = None

    def start(self, collect):
        self.thread = threading.Thread(target=self._run, args=(collect,), daemon=True)
        self.thread.start()

    def _run(self, collect):
        while not self.stop_event.wait(SAMPLE_INTERVAL):
            try:
                sample = collect()
            except Exception as e:  # noqa: BLE001 - sampling must not stop reporting
                log.warning("sample: %s", e)
                continue
            if not sample or not sample.get("metrics"):
                continue
            with self.lock:
                self.samples.append(sample)
                del self.samples[:-self.limit]

    def snapshot(self):
        with self.lock:
            return list(self.samples)

    def drop_through(self, collected_at):
        with self.lock:
            self.samples = [s for s in self.samples if s.get("collected_at", "") > collected_at]

    def stop(self):
        self.stop_event.set()
        if self.thread is not None:
            self.thread.join(timeout=2)

class _LoopState:
    def __init__(self):
        self.backoff = 30
        self.last_error = None
        self.samples = []


def _wait_or_wake(stop, wake, seconds, state_dir=None):
    """Sleep for seconds, but return early when the orchestrator's retry
    command or the local web UI's retry request arrives. Returns False when
    the loop should stop."""
    deadline = time.monotonic() + seconds
    while not stop.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        tick = min(remaining, 1.0)
        if wake is not None:
            if wake.wait(tick):
                wake.clear()
                return not stop.is_set()
        else:
            stop.wait(tick)
        if state_dir is not None and _retry_requested(state_dir):
            return not stop.is_set()
    return False


def _retry_requested(state_dir):
    """Consume the local web UI's retry request, if one is pending."""
    try:
        os.unlink(settings.retry_path(state_dir))
    except FileNotFoundError:
        return False
    except OSError as e:
        log.warning("report: cannot consume the retry request: %s", e)
        return True
    return True


def _numeric_sample(report):
    """Keep only finite numeric readings for the backfill buffer."""
    metrics = {}
    for metric in report.get("metrics", []):
        value = metric.get("value")
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)):
            key = str(metric.get("key") or "")
            if key:
                metrics[key] = float(value)
    return metrics


def _report_cycle(state_dir, identity, console_host, started_epoch, loop, sampler=None):
    """One load/build/post round. Returns the seconds to wait before the next one.

    The status file is written once per cycle (SD-card friendly)."""
    settings_cfg, err = settings.load(state_dir)
    if err:
        if err != loop.last_error:
            log.warning("report: %s", err)
            loop.last_error = err
        return 10
    if not settings_cfg:
        return 10
    loop.last_error = None

    runtime = read_runtime(state_dir)
    try:
        host = _host_metrics(state_dir)
    except Exception as e:  # noqa: BLE001 - a metrics failure must not stop reports
        log.warning("host metrics unavailable: %s", e)
        host = {}
    capabilities = control.CAPABILITIES if settings_cfg.get("control_key") else []
    status = settings.read_status(state_dir)
    attempt = _now()
    report = payload.build_report(
        runtime=runtime,
        host=host,
        identity=identity,
        adopted=config.is_adopted(state_dir),
        console=console_host,
        capabilities=capabilities,
        started_epoch=started_epoch,
        outage=_outage_summary(status, attempt),
    )
    sample = {
        "collected_at": report["collected_at"],
        "metrics": _numeric_sample(report),
    }
    if sample["metrics"]:
        loop.samples.append(sample)
        del loop.samples[:-480]
    buffered = list(loop.samples)
    if sampler is not None:
        buffered.extend(sampler.snapshot())
    unique = {}
    for item in buffered:
        at = item.get("collected_at", "")
        if at and at < report["collected_at"] and item.get("metrics"):
            unique[at] = item
    merged = [unique[k] for k in sorted(unique)][-480:]
    if merged:
        report["samples"] = merged
    fields = {"last_attempt": attempt, "target": settings_cfg["endpoint"]}
    try:
        _, response = client.post_report(_post_cfg(settings_cfg), report)
    except client.Unauthorized:
        log.warning("report: unauthorized; check the report key")
        settings.write_status(state_dir, **fields, last_status=401, last_error="unauthorized")
        return 300
    except client.RateLimited as e:
        settings.write_status(state_dir, **fields, last_status=429, last_error="rate limited")
        return e.retry_after or settings_cfg["interval"]
    except client.IntegrationUnavailable as e:
        wait = e.retry_after or 300
        log.warning("report: integration not loaded; retrying in %ss", wait)
        settings.write_status(state_dir, **fields, last_status=503,
                              last_error="integration_not_loaded")
        return wait
    except client.UnknownIntegration:
        log.warning("report: integration is not installed on the orchestrator; retrying in 3600s")
        settings.write_status(state_dir, **fields, last_status=422,
                              last_error="unknown_integration")
        return 3600
    except client.Invalid as e:
        wait = 300 if e.code == "kind_mismatch" else settings_cfg["interval"]
        log.warning("report: rejected: %s", e)
        settings.write_status(state_dir, **fields, last_status=e.status or 400,
                              last_error=str(e))
        return wait
    except Exception as e:  # noqa: BLE001 - network/TLS errors
        log.warning("report: post failed: %s", e)
        settings.write_status(state_dir, **fields, **_outage_failure_fields(status, e),
                              last_status=getattr(e, "status", None) or 0,
                              last_error=str(e))
        wait = max(30, min(300, loop.backoff))
        loop.backoff = min(loop.backoff * 2, 300)
        return wait

    loop.backoff = 30
    loop.samples.clear()
    if sampler is not None:
        sampler.drop_through(report["collected_at"])
    fields.update(last_success=_now(), last_status=202, last_error="",
                  camera_names=client.reported_camera_names(response))
    if status.get("outage_active"):
        fields.update(OUTAGE_CLEARED)
    settings.write_status(state_dir, **fields)
    return settings_cfg["interval"]


def report_loop(state_dir, identity, console_host, started_epoch, stop, wake=None):
    loop = _LoopState()
    def collect_sample():
        cfg, err = settings.load(state_dir)
        if err or not cfg:
            return None
        runtime = read_runtime(state_dir)
        try:
            host = _host_metrics(state_dir)
        except Exception as e:  # noqa: BLE001
            log.warning("sample: host metrics unavailable: %s", e)
            host = {}
        report = payload.build_report(
            runtime=runtime, host=host, identity=identity,
            adopted=config.is_adopted(state_dir), console=console_host,
            capabilities=[], started_epoch=started_epoch, outage=None,
        )
        return {"collected_at": report["collected_at"], "metrics": _numeric_sample(report)}
    sampler = _SampleBuffer()
    sampler.start(collect_sample)
    try:
        if settings.read_status(state_dir).get("outage_active"):
            settings.write_status(state_dir, outage_restarted=True)
    except OSError as e:
        log.warning("report: cannot update the status file: %s", e)
    try:
        while not stop.is_set():
            try:
                wait = _report_cycle(state_dir, identity, console_host, started_epoch, loop, sampler)
            except Exception:  # noqa: BLE001 - one bad cycle must not end reporting
                log.exception("report: cycle failed")
                wait = 30
            if not _wait_or_wake(stop, wake, wait, state_dir):
                return
    finally:
        sampler.stop()


def main():
    cfg = config.load_config_and_logging(sys.argv[1:])
    ap = argparse.ArgumentParser(description=__doc__)
    config.add_common_flags(ap)
    ap.add_argument("--state-dir", default=None,
                    help="instance state directory; runtime.json and orchestrator.json live here")
    ap.add_argument("--bind-ip", default="0.0.0.0")
    ap.add_argument("--hostname", default=cfg["hostname"])
    ap.add_argument("--device-id", default=cfg["device_id"])
    args = ap.parse_args()

    state_dir = args.state_dir or config.default_state_dir()
    os.makedirs(state_dir, exist_ok=True)
    identity = _identity(cfg, args, state_dir)
    console_host = config.console_host(state_dir, cfg)
    started_epoch = time.time()
    stop = threading.Event()
    # The control loop sets this when the orchestrator queues an
    # orchestrator.retry command; the reporter then skips its backoff.
    wake = threading.Event()

    def _stop(*_):
        stop.set()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    try:
        loaded, err = settings.load(state_dir)
    except Exception as e:  # noqa: BLE001 - the loops retry; never exit run_all over it
        loaded, err = None, str(e)
    if err:
        log.warning("orchestrator settings: %s", err)
    elif not loaded:
        log.info("orchestrator settings are empty; configure them in the local web UI")

    threads = [
        threading.Thread(target=report_loop,
                         args=(state_dir, identity, console_host, started_epoch, stop, wake),
                         name="orchestrator-report", daemon=True),
        threading.Thread(target=control.run_loop,
                         args=(lambda: settings.load(state_dir), control.Runner(state_dir, wake), stop),
                         name="orchestrator-control", daemon=True),
    ]
    for thread in threads:
        thread.start()
    try:
        while not stop.is_set():
            if not any(thread.is_alive() for thread in threads):
                break
            stop.wait(1)
    except KeyboardInterrupt:
        stop.set()
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
