# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""Build diy.info/v1 reports for a diy-port instance."""
import math
from datetime import datetime, timezone

SCHEMA = "diy.info/v1"
KIND = "diy-port"
MODEL = "UVC AI Port"
RUNTIME_MAX_AGE_S = 30


def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None  # NaN/inf: not valid JSON, and int() of it raises
    return value


def _metric(key, label, unit, value):
    return {"key": key, "label": label, "unit": unit, "value": value}


def _state(key, label, value, severity):
    return {"key": key, "label": label, "value": value, "severity": severity}


def runtime_age(runtime, now):
    if not runtime:
        return None
    raw = runtime.get("written_at")
    if not isinstance(raw, str):
        return None
    try:
        written = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if written.tzinfo is None:
        written = written.replace(tzinfo=timezone.utc)
    return max(0.0, (now.astimezone(timezone.utc)
                     - written.astimezone(timezone.utc)).total_seconds())


def runtime_fresh(runtime, now):
    age = runtime_age(runtime, now)
    return age is not None and age <= RUNTIME_MAX_AGE_S


def _host_metrics(host):
    out = []
    cpu = _num(host.get("cpu_percent"))
    if cpu is not None:
        out.append(_metric("cpu.percent", "CPU", "percent", round(cpu, 1)))
    gpu = _num(host.get("gpu_percent"))
    if gpu is not None:
        out.append(_metric("gpu.percent", "GPU", "percent", round(gpu, 1)))
    npu = host.get("npu") or {}
    npu_avg = _num(npu.get("average")) if isinstance(npu, dict) else None
    if npu_avg is not None:
        out.append(_metric("npu.percent", "NPU", "percent", round(npu_avg, 1)))

    used_mb = _num(host.get("mem_used_mb"))
    total_mb = _num(host.get("mem_total_mb"))
    if used_mb is not None:
        out.append(_metric("mem.used_bytes", "Memory used", "bytes", int(used_mb * 1048576)))
    if total_mb is not None:
        out.append(_metric("mem.total_bytes", "Memory total", "bytes", int(total_mb * 1048576)))

    temp = _num(host.get("temp"))
    if temp is not None:
        out.append(_metric("temp.celsius", "Temperature", "celsius", round(temp, 1)))
    storage = host.get("storage") or {}
    if isinstance(storage, dict):
        total = _num(storage.get("total_bytes"))
        used = _num(storage.get("used_bytes"))
        if total is not None:
            out.append(_metric("storage.total_bytes", "Storage total", "bytes", int(total)))
        if used is not None:
            out.append(_metric("storage.used_bytes", "Storage used", "bytes", int(used)))
    return out


COUNTER_TYPES = ("person", "vehicle", "animal", "face", "licensePlate")


def _camera_totals(cameras):
    """(detections, plates_read, faces_matched) summed across every camera."""
    detections = plates = faces = 0
    for cam in cameras.values():
        if not isinstance(cam, dict):
            continue
        counts = cam.get("detections")
        if isinstance(counts, dict):
            detections += sum(
                int(v) for v in (_num(counts.get(t)) for t in COUNTER_TYPES) if v is not None)
        plates += int(_num(cam.get("plates_read")) or 0)
        faces += int(_num(cam.get("faces_matched")) or 0)
    return detections, plates, faces


def _camera_entities(cameras):
    entities = []
    for device_id in sorted(cameras):
        cam = cameras.get(device_id) or {}
        if not isinstance(cam, dict):
            continue
        online = bool(cam.get("online"))
        metrics = []
        fps = _num(cam.get("fps"))
        if fps is not None:
            metrics.append(_metric("fps", "FPS", "count", fps))
        inference = _num(cam.get("inference_ms"))
        if inference is not None:
            metrics.append(_metric("inference_ms", "Inference", "count", inference))
        for key, label in (("frames", "Frames (1m)"), ("analysed", "Analysed (1m)"),
                           ("skipped", "Skipped (1m)")):
            value = _num(cam.get(key))
            if value is not None:
                metrics.append(_metric(key, label, "count", int(value)))
        counts = cam.get("detections")
        if isinstance(counts, dict):
            for object_type, key, label in (
                    ("person", "detections.person", "Person detections"),
                    ("vehicle", "detections.vehicle", "Vehicle detections"),
                    ("animal", "detections.animal", "Animal detections"),
                    ("face", "detections.face", "Face detections"),
                    ("licensePlate", "detections.license_plate",
                     "License plate detections")):
                value = _num(counts.get(object_type))
                if value is not None:
                    metrics.append(_metric(key, label, "count", int(value)))
        for field, key, label in (("plates_read", "plates.read", "License plates read"),
                                  ("faces_matched", "faces.matched", "Faces matched")):
            value = _num(cam.get(field))
            if value is not None:
                metrics.append(_metric(key, label, "count", int(value)))
        width = _num(cam.get("width"))
        height = _num(cam.get("height"))
        states = []
        if width and height:
            states.append(_state("stream", "Stream", f"{int(width)}x{int(height)}", "info"))
        ip = cam.get("ip")
        if isinstance(ip, str) and ip:
            states.append(_state("ip", "IP", ip, "info"))
        if not online:
            age = _num(cam.get("last_frame_age"))
            states.append(_state("offline", "Offline",
                                 f"{age:.0f}s" if age is not None else "unknown", "error"))
        entities.append({
            "id": device_id,
            "kind": "camera",
            "name": device_id,
            "health": "ok" if online else "error",
            "metrics": metrics,
            "states": states,
        })

        if width and height:
            stream_metrics = [
                _metric("width", "Width", "count", int(width)),
                _metric("height", "Height", "count", int(height)),
            ]
            if fps is not None:
                stream_metrics.append(_metric("fps", "FPS", "count", fps))
            stream_states = []
            codec = cam.get("codec")
            if codec:
                stream_states.append(_state("codec", "Codec", codec, "info"))
            entities.append({
                "id": f"stream-{device_id}",
                "kind": "stream",
                "name": device_id,
                "health": "ok" if online else "degraded",
                "metrics": stream_metrics,
                "states": stream_states,
            })
    return entities


def build_report(*, runtime, host, identity, adopted, console, capabilities,
                 started_epoch, now=None, outage=None):
    now = now or datetime.now(timezone.utc)
    fresh = runtime_fresh(runtime, now)
    cameras = runtime.get("cameras") if isinstance(runtime, dict) else {}
    if not isinstance(cameras, dict):
        cameras = {}
    online = sum(1 for cam in cameras.values() if isinstance(cam, dict) and cam.get("online"))
    total = len(cameras)

    if not fresh:
        health = "degraded" if adopted else "error"
    elif not adopted:
        health = "degraded"
    elif total and online < total:
        health = "degraded"
    else:
        health = "ok"

    metrics = _host_metrics(host or {})
    if fresh:
        metrics.extend([
            _metric("cameras.online", "Cameras online", "count", online),
            _metric("cameras.total", "Cameras total", "count", total),
        ])
    if fresh and total:
        detections, plates, faces = _camera_totals(cameras)
        metrics.extend([
            _metric("detections.total", "Detections (since start)", "count", detections),
            _metric("plates.read", "License plates read", "count", plates),
            _metric("faces.matched", "Faces matched", "count", faces),
        ])

    uptime = 0
    if started_epoch:
        uptime = max(0, int(now.timestamp() - started_epoch))

    if fresh:
        runtime_state = _state("runtime", "Runtime", "fresh", "ok")
    elif runtime:
        runtime_state = _state("runtime", "Runtime", "stale", "warn")
    else:
        runtime_state = _state("runtime", "Runtime", "missing", "warn")

    model = (identity.get("model") if isinstance(identity, dict) else "") or MODEL
    report = {
        "schema": SCHEMA,
        "collected_at": now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "kind": KIND,
        "instance": {
            "id": identity.get("id") or "diy-port",
            "name": identity.get("name") or identity.get("id") or "diy-port",
            "model": model,
            "version": identity.get("version") or "",
            "address": identity.get("address") or "",
            "uptime_seconds": uptime,
            "health": health,
            "adopted": bool(adopted),
        },
        "metrics": metrics,
        "states": [
            _state("adopted", "Adopted", bool(adopted), "ok" if adopted else "warn"),
            _state("console", "Console", console or "unset", "ok" if console else "warn"),
            _state("firmware", "Firmware", identity.get("version") or "unknown", "info"),
            runtime_state,
        ],
        "entities": _camera_entities(cameras) if fresh else [],
        "capabilities": list(capabilities or []),
    }
    if outage:
        report["outage"] = outage
    return report
