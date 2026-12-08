# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 hutchx86
"""Unit tests for the diy-port orchestrator payload, settings and actions."""
import json
import math
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from unittest import mock

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
for _path in (_ROOT, os.path.join(_ROOT, "stage6_orchestrator")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import client  # noqa: E402
import control  # noqa: E402
import payload  # noqa: E402
import settings  # noqa: E402

for _key in [k for k in os.environ if k.startswith("DIY_ORCHESTRATOR_")]:
    os.environ.pop(_key, None)


def runtime(now, online=True):
    return {
        "written_at": now.isoformat().replace("+00:00", "Z"),
        "cameras": {
            "cam-1": {
                "online": online, "fps": 30, "inference_ms": 38, "frames": 100,
                "analysed": 50, "skipped": 50, "width": 1920, "height": 1080,
                "codec": "h264", "ip": "192.0.2.61",
                "last_frame_age": 1.0 if online else 40.0,
            },
        },
    }


def host():
    return {
        "cpu_percent": 33.3, "mem_used_mb": 1024, "mem_total_mb": 2048,
        "gpu_percent": 10.0, "npu": {"average": 62.0}, "temp": 61.2,
        "storage": {"total_bytes": 1000, "used_bytes": 500},
    }


class TestPayload(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)

    def build(self, rt=None, adopted=True, outage=None):
        return payload.build_report(
            runtime=rt, host=host(),
            identity={"id": "dev", "name": "AI Port", "address": "192.0.2.10",
                      "version": "5.1.12.67"},
            adopted=adopted, console="console.example",
            capabilities=control.CAPABILITIES,
            started_epoch=self.now.timestamp() - 60, now=self.now, outage=outage)

    def test_model_follows_identity(self):
        report = payload.build_report(
            runtime=None, host=host(),
            identity={"id": "dev", "name": "AI Port", "model": "UP AI PORT X"},
            adopted=False, console="", capabilities=[],
            started_epoch=self.now.timestamp(), now=self.now)
        self.assertEqual(report["instance"]["model"], "UP AI PORT X")

    def test_ok_report(self):
        report = self.build(runtime(self.now))
        self.assertEqual(report["schema"], "diy.info/v1")
        self.assertEqual(report["kind"], "diy-port")
        self.assertEqual(report["instance"]["model"], "UVC AI Port")
        self.assertEqual(report["instance"]["health"], "ok")
        keys = {m["key"] for m in report["metrics"]}
        for key in ("cpu.percent", "gpu.percent", "npu.percent", "mem.used_bytes",
                    "mem.total_bytes", "temp.celsius", "storage.used_bytes",
                    "cameras.online", "cameras.total"):
            self.assertIn(key, keys)
        kinds = [e["kind"] for e in report["entities"]]
        self.assertEqual(kinds.count("camera"), 1)
        self.assertEqual(kinds.count("stream"), 1)
        camera = [e for e in report["entities"] if e["kind"] == "camera"][0]
        states = {s["key"]: s["value"] for s in camera["states"]}
        self.assertEqual(states["ip"], "192.0.2.61")
        self.assertEqual(report["capabilities"], control.CAPABILITIES)

    def test_outage_summary_is_included(self):
        outage = {"start": "2026-12-04T06:00:00Z", "end": "2026-12-04T10:00:00Z",
                  "failures": 12, "last_error": "connection refused", "restarted": True}
        report = self.build(runtime(self.now), outage=outage)
        self.assertEqual(report["outage"], outage)

    def test_offline_camera_degrades(self):
        report = self.build(runtime(self.now, online=False))
        self.assertEqual(report["instance"]["health"], "degraded")
        camera = [e for e in report["entities"] if e["kind"] == "camera"][0]
        self.assertEqual(camera["health"], "error")
        states = {s["key"]: s["value"] for s in camera["states"]}
        self.assertIn("offline", states)
        self.assertEqual(states["ip"], "192.0.2.61")

    def test_camera_detection_metrics_and_totals(self):
        rt = runtime(self.now)
        rt["cameras"]["cam-1"].update({
            "detections": {"person": 4, "vehicle": 2, "animal": 1, "face": 3,
                           "licensePlate": 1},
            "plates_read": 2, "faces_matched": 1,
        })
        rt["cameras"]["cam-2"] = dict(
            rt["cameras"]["cam-1"],
            detections={"person": 1, "vehicle": 0, "animal": 0, "face": 0,
                        "licensePlate": 0},
            plates_read=1, faces_matched=0)
        report = self.build(rt)

        cameras = {e["id"]: e for e in report["entities"] if e["kind"] == "camera"}
        cam = {m["key"]: m for m in cameras["cam-1"]["metrics"]}
        self.assertEqual(cam["detections.person"]["value"], 4)
        self.assertEqual(cam["detections.vehicle"]["value"], 2)
        self.assertEqual(cam["detections.animal"]["value"], 1)
        self.assertEqual(cam["detections.face"]["value"], 3)
        self.assertEqual(cam["detections.license_plate"]["value"], 1)
        self.assertEqual(cam["plates.read"]["value"], 2)
        self.assertEqual(cam["faces.matched"]["value"], 1)
        self.assertEqual(cam["detections.person"]["label"], "Person detections")
        self.assertEqual(cam["plates.read"]["label"], "License plates read")
        for key in ("fps", "inference_ms", "frames", "analysed", "skipped"):
            self.assertIn(key, cam)

        totals = {m["key"]: m for m in report["metrics"]}
        self.assertEqual(totals["detections.total"]["value"], 12)
        self.assertEqual(totals["detections.total"]["label"], "Detections (since start)")
        self.assertEqual(totals["plates.read"]["value"], 3)
        self.assertEqual(totals["faces.matched"]["value"], 1)

    def test_missing_runtime_is_error_when_not_adopted(self):
        report = self.build(None, adopted=False)
        self.assertEqual(report["instance"]["health"], "error")
        self.assertEqual(report["entities"], [])
        states = {s["key"]: s for s in report["states"]}
        self.assertEqual(states["runtime"]["value"], "missing")

    def test_stale_runtime_omits_cameras(self):
        old = self.now - timedelta(seconds=60)
        report = self.build(runtime(old))
        self.assertEqual(report["entities"], [])
        self.assertNotIn("cameras.total", {m["key"] for m in report["metrics"]})


class TestClientConfig(unittest.TestCase):
    def test_url_rejects_credentials_and_queries(self):
        with self.assertRaises(ValueError):
            client.validate_url("https://" + "u:p" + "@orch.example/api/v1/report")
        with self.assertRaises(ValueError):
            client.validate_url("https://orch.example/api/v1/report?x=1")

    def test_url_plain_http_policy(self):
        for good in ("http://127.0.0.1:8080/api/v1/report",
                     "http://10.0.0.5:8080/api/v1/report",
                     "http://100.64.0.1:8080/api/v1/report",
                     "http://[fd00::1]:8080/api/v1/report"):
            client.validate_url(good)
        for bad in ("http://orch.example:8080/api/v1/report",
                    "http://192.0.2.10:8080/api/v1/report",
                    "http://169.254.10.5:8080/api/v1/report"):
            with self.assertRaises(ValueError):
                client.validate_url(bad)
        with mock.patch.dict(os.environ, {"DIY_ORCHESTRATOR_ALLOW_HTTP": "1"}):
            client.validate_url("http://orch.example:8080/api/v1/report")

    def test_retry_after_is_capped(self):
        self.assertEqual(client._retry_after({"Retry-After": "999999"}),
                         client.MAX_RETRY_AFTER)
        soon = datetime.now(timezone.utc) + timedelta(minutes=1)
        value = parsedate_to_datetime(soon.strftime("%a, %d %b %Y %H:%M:%S +0000"))
        self.assertGreater(client._retry_after({"Retry-After": value.strftime("%a, %d %b %Y %H:%M:%S +0000")}), 0)

    def test_url_rejects_other_schemes_and_missing_hosts(self):
        for bad in ("", "orch.example/api/v1/report", "ftp://orch.example/x",
                    "http:///api/v1/report"):
            with self.assertRaises(ValueError):
                client.validate_url(bad)

    def test_reported_camera_names_normalizes_macs_and_drops_bad_entries(self):
        names = client.reported_camera_names({"camera_names": {
            "02:00:00:00:00:01": "Driveway",
            "02-00-00-00-00-02": "Side gate",
            "020000000003": "  ",
            "020000000004": 7,
        }})
        self.assertEqual(names, {"020000000001": "Driveway",
                                 "020000000002": "Side gate"})
        self.assertEqual(client.reported_camera_names({}), {})
        self.assertEqual(client.reported_camera_names({"camera_names": []}), {})

    def test_post_report_returns_the_response_body(self):
        class Response:
            status = 202
            headers = {}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _n):
                return json.dumps({"accepted": True,
                                   "camera_names": {"020000000001": "Driveway"}}).encode()

        status, body = client.post_report(
            {"endpoint": "http://orch.example/api/v1/report", "key": "diyo_x", "ca": None},
            {"schema": "diy.info/v1"},
            urlopen=lambda *a, **k: Response())
        self.assertEqual(status, 202)
        self.assertEqual(client.reported_camera_names(body), {"020000000001": "Driveway"})

    def test_integration_boundary_errors_are_distinct(self):
        with self.assertRaises(client.UnknownIntegration) as ctx:
            client._raise_for_status(422, b'{"error":{"code":"unknown_integration"}}')
        self.assertEqual(ctx.exception.code, "unknown_integration")

        with self.assertRaises(client.IntegrationUnavailable) as ctx:
            client._raise_for_status(503, b'{"error":{"code":"integration_not_loaded"}}',
                                     {"Retry-After": "60"})
        self.assertEqual(ctx.exception.retry_after, 60)

        with self.assertRaises(client.Invalid) as ctx:
            client._raise_for_status(409, b'{"error":{"code":"kind_mismatch"}}')
        self.assertEqual(ctx.exception.code, "kind_mismatch")


class TestSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def save(self, **kw):
        base = {
            "endpoint": "https://orch.example/api/v1/report",
            "report_key": "diyo_report",
            "control_key": "",
            "interval": 30,
            "ca": "",
        }
        base.update(kw)
        return settings.save(self.d, **base)

    def test_save_file_only_and_summary(self):
        _, err = self.save(control_key="diyo_control")
        self.assertEqual(err, "")
        cfg, err = settings.load(self.d)
        self.assertEqual(err, "")
        self.assertEqual(cfg["source"], "file")
        self.assertEqual(cfg["commands_url"], "https://orch.example/api/v1/commands")
        summary = settings.summary(self.d, allow_env=False)
        self.assertTrue(summary["report_key_set"])
        self.assertTrue(summary["control_key_set"])
        self.assertNotIn("diyo_report", json.dumps(summary))
        self.assertNotIn("diyo_control", json.dumps(summary))

    def test_blank_keys_keep_existing(self):
        self.save(control_key="diyo_control")
        cfg, err = self.save(report_key="", control_key="")
        self.assertEqual(err, "")
        self.assertEqual(cfg["report_key"], "diyo_report")
        self.assertEqual(cfg["control_key"], "diyo_control")

    def test_file_only_save_ignores_environment(self):
        with mock.patch.dict(os.environ, {
                "DIY_ORCHESTRATOR_ENDPOINT": "https://env.example/api/v1/report",
                "DIY_ORCHESTRATOR_KEY": "diyo_env"}):
            _, err = settings.save(
                self.d, endpoint="https://orch.example/api/v1/report",
                report_key="", control_key="", interval=30, ca="", allow_env=False)
            self.assertIn("report key", err)


class TestActions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.instances = [{"name": "main", "state_dir": self.d, "mode": "macvlan"}]
        self.patch = mock.patch.object(control.instance_manager, "list_instances",
                                       return_value=self.instances)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def runner(self):
        return control.Runner(self.d)

    def test_create_passes_parameters_and_warns(self):
        runner = self.runner()
        posts = []
        with mock.patch.object(control.instance_manager, "create_instance",
                               return_value={"name": "lab2", "ip": "192.0.2.20"}) as create:
            runner.handle({"id": "c1", "action": "instance.create",
                           "params": {"name": "lab2", "iface": "eth0", "mac": "fixture-mac"}},
                          lambda *p: posts.append(p))
        create.assert_called_once_with("lab2", parent_iface="eth0", mac="fixture-mac")
        self.assertEqual(posts[0][1], "succeeded")
        self.assertTrue(posts[0][2]["warnings"])

    def test_restart_posts_before_restarting(self):
        runner = self.runner()
        order = []
        with mock.patch.object(control.instance_manager, "refresh_instance",
                               side_effect=lambda name: order.append(("restart", name))):
            runner.handle({"id": "c2", "action": "instance.restart",
                           "params": {"name": "main"}},
                          lambda *p: order.append(("post", p[1])))
        self.assertEqual(order, [("post", "succeeded"), ("restart", "main")])

    def test_restart_happens_even_if_result_post_fails(self):
        runner = self.runner()
        calls = []
        with mock.patch.object(control.instance_manager, "refresh_instance",
                               side_effect=lambda name: calls.append(name)):
            runner.handle({"id": "c2b", "action": "instance.restart",
                           "params": {"name": "main"}},
                          lambda *p: (_ for _ in ()).throw(OSError("offline")))
        self.assertEqual(calls, ["main"])

    def test_wrong_instance_refused(self):
        runner = self.runner()
        posts = []
        runner.handle({"id": "c3", "action": "instance.restart",
                       "params": {"name": "other"}}, lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "failed")
        self.assertIn("wrong_instance", posts[0][3])

    def test_model_switch_refuses_unknown_model(self):
        runner = self.runner()
        posts = []
        runner.handle({"id": "c4", "action": "instance.model",
                       "params": {"name": "main", "model": "AI Port Z"}},
                      lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "failed")
        self.assertIn("model must be", posts[0][3])

    def test_model_switch_refused_with_camera(self):
        runner = self.runner()
        posts = []
        with mock.patch.object(control, "_camera_count", return_value=1):
            runner.handle({"id": "c3m", "action": "instance.model",
                           "params": {"name": "main", "model": "AI Port X"}},
                          lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "failed")
        self.assertIn("unpair all cameras", posts[0][3])

    def test_model_switch_writes_identity_and_never_the_name(self):
        runner = self.runner()
        order = []
        written = {}

        def write(_path, values):
            written.update(values)
            return sorted(values), ""

        def restart(_dir, instance=None):
            order.append(("restart", instance))

        with mock.patch.object(control, "_camera_count", return_value=0), \
                mock.patch.object(control.targets, "detect",
                               return_value={"env_file": self.d + "/diyport.env", "env_writable": True,
                                             "note": ""}), \
                mock.patch.object(control.envfile, "write_identity", side_effect=write), \
                mock.patch.object(control.config, "pin_fw_version",
                                  side_effect=lambda _dir, version: order.append(("pin", version))), \
                mock.patch.object(control.targets, "restart", side_effect=restart), \
                mock.patch.object(control.config, "set_device_name",
                                  side_effect=AssertionError("the device name must not change")):
            runner.handle({"id": "c5", "action": "instance.model",
                           "params": {"name": "main", "model": "AI Port X"}},
                          lambda *p: order.append(("post", p[1])))

        self.assertEqual(written["AIPORT_SYSID"], "0xa5f5")
        self.assertEqual(written["AIPORT_PLATFORM"], "UP AI PORT X")
        self.assertEqual(written["AIPORT_DISCOVERY_PLATFORM"], "UP-AI-Port")
        self.assertEqual(written["AIPORT_FW_VERSION"], "5.4.1")
        self.assertEqual(written["AIPORT_DISCOVERY_FW_VERSION"],
                         "aiportX.qcs8550.v5.4.1.emu.261103.0000")
        self.assertEqual(order, [("pin", "5.4.1"), ("post", "succeeded"),
                                 ("restart", "main")])

    def test_destroy_requires_confirm_and_posts_before(self):
        runner = self.runner()
        posts = []
        runner.handle({"id": "c6", "action": "instance.destroy",
                       "params": {"name": "main", "confirm_name": "wrong"}},
                      lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "failed")

        order = []
        with mock.patch.object(control.instance_manager, "destroy_instance",
                               side_effect=lambda name, keep_state=False:
                               order.append(("destroy", name, keep_state))):
            runner.handle({"id": "c7", "action": "instance.destroy",
                           "params": {"name": "main", "confirm_name": "main"}},
                          lambda *p: order.append(("post", p[1])))
        self.assertEqual(order, [("post", "succeeded"), ("destroy", "main", True)])

    def test_set_interval_updates_config(self):
        _, err = settings.save(
            self.d, endpoint="https://orch.example/api/v1/report",
            report_key="diyo_report", control_key="diyo_control",
            interval=30, ca="", allow_env=False)
        self.assertEqual(err, "")
        posts = []
        self.runner().handle(
            {"id": "c9", "action": "settings.set_interval",
             "params": {"seconds": 5}},
            lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "succeeded")
        cfg, err = settings.load(self.d)
        self.assertEqual(err, "")
        self.assertEqual(cfg["interval"], 5)

    def test_settings_get_returns_the_catalog(self):
        with open(os.path.join(self.d, "diyport.env"), "w") as f:
            f.write("AIPORT_FACE_THRESH=0.7\n")
        posts = []
        self.runner().handle({"id": "s1", "action": "settings.get", "params": {}},
                             lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "succeeded")
        snap = posts[0][2]["settings"]
        modules = {m["id"]: m for m in snap["modules"]}
        self.assertIn("faces", modules)
        self.assertEqual(modules["faces"]["enable"]["key"], "AIPORT_FACE")
        system = {row["key"]: row for row in snap["system"]}
        self.assertIn("AIPORT_DEBUG", system)
        self.assertTrue(snap["target"]["env_file"].endswith("diyport.env"))

    def test_settings_set_writes_and_returns_a_fresh_snapshot(self):
        posts = []
        self.runner().handle(
            {"id": "s2", "action": "settings.set",
             "params": {"values": json.dumps({"AIPORT_FACE_THRESH": "0.9"})}},
            lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "succeeded")
        self.assertEqual(posts[0][2]["changed"], ["AIPORT_FACE_THRESH"])
        with open(os.path.join(self.d, "diyport.env")) as f:
            self.assertIn("AIPORT_FACE_THRESH=0.9", f.read())
        faces = next(m for m in posts[0][2]["settings"]["modules"] if m["id"] == "faces")
        row = next(s for s in faces["settings"] if s["key"] == "AIPORT_FACE_THRESH")
        self.assertEqual(row["value"], "0.9")

    def test_settings_set_rejects_an_unknown_key(self):
        posts = []
        self.runner().handle(
            {"id": "s3", "action": "settings.set",
             "params": {"values": {"NOPE": "1"}}},
            lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "failed")
        self.assertIn("unknown setting", posts[0][3])

    def test_settings_restart_posts_before_restarting(self):
        order = []
        with mock.patch.object(control.targets, "restart",
                               side_effect=lambda *a, **k: order.append("restart")):
            self.runner().handle(
                {"id": "s4", "action": "settings.restart", "params": {}},
                lambda *p: order.append("post"))
        self.assertEqual(order, ["post", "restart"])

    def test_settings_save_and_restart_posts_before_restarting(self):
        order = []
        with mock.patch.object(control.targets, "restart",
                               side_effect=lambda *a, **k: order.append("restart")):
            self.runner().handle(
                {"id": "s5", "action": "settings.set",
                 "params": {"values": {"AIPORT_FACE_THRESH": "0.9"}, "restart": True}},
                lambda *p: order.append("post"))
        self.assertEqual(order, ["post", "restart"])

    def test_duplicate_posts_same_result_without_redoing(self):
        runner = self.runner()
        posts = []
        calls = []
        with mock.patch.object(control.instance_manager, "refresh_instance",
                               side_effect=lambda name: calls.append(name)):
            runner.handle({"id": "c8", "action": "instance.restart",
                           "params": {"name": "main"}}, lambda *p: posts.append(p))
            runner.handle({"id": "c8", "action": "instance.restart",
                           "params": {"name": "main"}}, lambda *p: posts.append(p))
        self.assertEqual(calls, ["main"])
        self.assertEqual([p[1] for p in posts], ["succeeded", "succeeded"])

    def test_list_is_host_level(self):
        runner = self.runner()
        posts = []
        runner.handle({"id": "c9", "action": "instance.list", "params": {}},
                      lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "succeeded")
        self.assertIn("instances", posts[0][2])



class TestReviewFixes(unittest.TestCase):
    """Regression tests for the 2026-12-04 review findings."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    # -- client ------------------------------------------------------------
    def test_redirect_is_refused_and_key_not_forwarded(self):
        seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/api/v1/report":
                    self.send_response(302)
                    self.send_header("Location", "/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self.send_response(202)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"{}")
            do_GET = do_POST

        server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}/api/v1/report"
        with self.assertRaises(client.OrchestratorError) as ctx:
            client.post_report({"endpoint": url, "key": "diyo_secret"}, {})
        self.assertEqual(ctx.exception.status, 302)
        self.assertIn("redirect", str(ctx.exception))
        self.assertEqual([p for p, _ in seen], ["/api/v1/report"])

    def _command_response(self, body):
        class Response:
            status = 200
            headers = {}

            def read(self, n=-1):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return lambda *a, **k: Response()

    def test_get_command_rejects_non_objects(self):
        for body in (b"[1]", b'"x"', b"5", b'{"command": [1]}', b'{"command": "x"}'):
            with self.subTest(body=body), self.assertRaises(client.Invalid):
                client.get_command("http://127.0.0.1/api/v1/commands", "diyo_c",
                                   urlopen=self._command_response(body))

    def test_get_command_accepts_wrapped_and_bare_objects(self):
        cmd = {"id": "1", "action": "instance.list"}
        for body in (json.dumps({"command": cmd}).encode(), json.dumps(cmd).encode()):
            self.assertEqual(client.get_command("http://127.0.0.1/api/v1/commands", "diyo_c",
                                                urlopen=self._command_response(body)), cmd)
        self.assertIsNone(client.get_command("http://127.0.0.1/api/v1/commands", "diyo_c",
                                             urlopen=self._command_response(b'{"command": null}')))

    # -- settings ----------------------------------------------------------
    def test_bad_environment_returns_an_error_instead_of_raising(self):
        for env in ({"DIY_ORCHESTRATOR_ENDPOINT": "http://o/wrong",
                     "DIY_ORCHESTRATOR_KEY": "diyo_k"},
                    {"DIY_ORCHESTRATOR_ENDPOINT": "http://127.0.0.1/api/v1/report",
                     "DIY_ORCHESTRATOR_KEY": "not-a-diyo-key"}):
            with self.subTest(env=env), mock.patch.dict(os.environ, env):
                cfg, err = settings.load(self.d)
                self.assertIsNone(cfg)
                self.assertIn("environment configuration", err)

    def test_environment_commands_endpoint_is_honoured(self):
        with mock.patch.dict(os.environ, {
                "DIY_ORCHESTRATOR_ENDPOINT": "http://127.0.0.1/api/v1/report",
                "DIY_ORCHESTRATOR_KEY": "diyo_k",
                "DIY_ORCHESTRATOR_COMMANDS_ENDPOINT": "http://127.0.0.1/custom/commands"}):
            cfg, err = settings.load(self.d)
        self.assertEqual(err, "")
        self.assertEqual(cfg["commands_url"], "http://127.0.0.1/custom/commands")

    def _save(self, **kw):
        base = {"endpoint": "https://orch.example/api/v1/report", "report_key": "",
                "control_key": "", "interval": 30, "ca": "", "allow_env": False}
        base.update(kw)
        return settings.save(self.d, **base)

    def test_host_change_requires_the_keys_again(self):
        self._save(report_key="diyo_report", control_key="diyo_control")
        _, err = self._save(endpoint="http://127.0.0.1:9999/api/v1/report")
        self.assertIn("report key", err)
        _, err = self._save(endpoint="http://127.0.0.1:9999/api/v1/report",
                            report_key="diyo_new")
        self.assertIn("control key", err)
        cfg, _ = settings.load(self.d, allow_env=False)
        self.assertEqual(cfg["endpoint"], "https://orch.example/api/v1/report")

        cfg, err = self._save(endpoint="https://other.example/api/v1/report",
                              report_key="diyo_new", clear_control_key=True)
        self.assertEqual(err, "")
        self.assertEqual(cfg["report_key"], "diyo_new")
        self.assertEqual(cfg["control_key"], "")

    def test_same_host_keeps_keys_and_port_change_counts_as_new_host(self):
        self._save(report_key="diyo_report", control_key="diyo_control")
        cfg, err = self._save(interval=5)
        self.assertEqual(err, "")
        self.assertEqual(cfg["control_key"], "diyo_control")
        _, err = self._save(endpoint="https://orch.example:8443/api/v1/report")
        self.assertIn("host changed", err)

    # -- control -----------------------------------------------------------
    def _runner(self):
        patch = mock.patch.object(control.instance_manager, "list_instances",
                                  return_value=[{"name": "main", "state_dir": self.d}])
        patch.start()
        self.addCleanup(patch.stop)
        return control.Runner(self.d)

    def test_outcome_survives_a_restart_and_is_not_repeated(self):
        calls = []
        with mock.patch.object(control.instance_manager, "refresh_instance",
                               side_effect=lambda name: calls.append(name)):
            self._runner().handle({"id": "r1", "action": "instance.restart",
                                   "params": {"name": "main"}},
                                  lambda *p: (_ for _ in ()).throw(OSError("offline")))
            posts = []
            control.Runner(self.d).handle({"id": "r1", "action": "instance.restart",
                                           "params": {"name": "main"}},
                                          lambda *p: posts.append(p))
        self.assertEqual(calls, ["main"])
        self.assertEqual(posts[0][1], "succeeded")

    def test_outcomes_file_is_bounded(self):
        runner = self._runner()
        for i in range(control.OUTCOMES_KEEP + 5):
            runner.handle({"id": f"x{i}", "action": "nope"}, lambda *p: None)
        with open(os.path.join(self.d, control.OUTCOMES_FILE)) as f:
            stored = json.load(f)
        self.assertEqual(len(stored), control.OUTCOMES_KEEP)
        self.assertNotIn("x0", stored)

    def test_non_object_command_is_ignored(self):
        posts = []
        for command in ([1], "x", 5):
            self._runner().handle(command, lambda *p: posts.append(p))
        self.assertEqual(posts, [])

    def test_dispatch_error_is_answered_once(self):
        runner = self._runner()
        posts = []
        with mock.patch.object(runner, "dispatch", side_effect=RuntimeError("boom")):
            runner.handle({"id": "e1", "action": "instance.list"}, lambda *p: posts.append(p))
        self.assertEqual(posts[0][1], "failed")
        self.assertIn("boom", posts[0][3])

    def test_set_interval_rejects_non_finite_and_bool(self):
        for value in (float("inf"), float("nan"), "inf", True, 1.5, 0):
            with self.subTest(value=value):
                seconds, err = control._interval_seconds({"seconds": value})
                self.assertIsNone(seconds)
                self.assertTrue(err)

    def test_run_loop_survives_a_failing_settings_load(self):
        stop = threading.Event()
        calls = []

        def load():
            calls.append(1)
            if len(calls) >= 3:
                stop.set()
            raise ValueError("bad env")

        control.run_loop(load, control.Runner(self.d), stop, interval=0.01)
        self.assertGreaterEqual(len(calls), 3)

    # -- payload -----------------------------------------------------------
    def test_non_finite_numbers_are_dropped(self):
        rep = payload.build_report(
            runtime=None, host={"cpu_percent": float("nan"), "mem_used_mb": float("inf"),
                                "temp": 50.0},
            identity={}, adopted=True, console="", capabilities=[], started_epoch=0)
        keys = [m["key"] for m in rep["metrics"]]
        self.assertEqual(keys, ["temp.celsius"])
        json.dumps(rep, allow_nan=False)
        self.assertFalse(any(isinstance(m["value"], float) and not math.isfinite(m["value"])
                             for m in rep["metrics"]))


class TestReporterLoop(unittest.TestCase):
    def setUp(self):
        import reporter  # noqa: E402 - imports sysinfo_server, so keep it local
        self.reporter = reporter
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def test_a_failing_cycle_does_not_end_the_loop(self):
        stop = threading.Event()
        calls = []

        def cycle(*a):
            calls.append(1)
            if len(calls) >= 2:
                stop.set()
            raise ValueError("bad")

        with mock.patch.object(self.reporter, "_report_cycle", side_effect=cycle), \
                mock.patch.object(stop, "wait", return_value=None):
            self.reporter.report_loop(self.d, {}, "", 0, stop)
        self.assertEqual(len(calls), 2)

    def test_success_writes_the_status_once_and_clears_the_outage(self):
        settings.save(self.d, endpoint="http://127.0.0.1/api/v1/report", report_key="diyo_r",
                      allow_env=False)
        settings.write_status(self.d, outage_active=True, outage_failures=3)
        writes = []
        real = settings.write_status
        with mock.patch.object(self.reporter, "_host_metrics", return_value={}), \
                mock.patch.object(self.reporter.client, "post_report",
                                  return_value=(202, {})), \
                mock.patch.object(self.reporter.settings, "write_status",
                                  side_effect=lambda d, **f: (writes.append(f), real(d, **f))):
            wait = self.reporter._report_cycle(
                self.d, {"id": "x"}, "", 0, self.reporter._LoopState())
        self.assertEqual(wait, settings.DEFAULT_INTERVAL)
        self.assertEqual(len(writes), 1)
        status = settings.read_status(self.d)
        self.assertFalse(status["outage_active"])
        self.assertEqual(status["last_status"], 202)
        self.assertIn("last_attempt", status)

    def test_failure_records_the_outage_in_one_write(self):
        settings.save(self.d, endpoint="http://127.0.0.1/api/v1/report", report_key="diyo_r",
                      allow_env=False)
        writes = []
        real = settings.write_status
        loop = self.reporter._LoopState()
        with mock.patch.object(self.reporter, "_host_metrics", return_value={}), \
                mock.patch.object(self.reporter.client, "post_report",
                                  side_effect=OSError("down")), \
                mock.patch.object(self.reporter.settings, "write_status",
                                  side_effect=lambda d, **f: (writes.append(f), real(d, **f))):
            self.assertEqual(self.reporter._report_cycle(self.d, {}, "", 0, loop), 30)
        self.assertEqual(len(writes), 1)
        self.assertEqual(loop.backoff, 60)
        status = settings.read_status(self.d)
        self.assertTrue(status["outage_active"])
        self.assertEqual(status["outage_failures"], 1)

    def test_integration_unavailable_uses_retry_after(self):
        settings.save(self.d, endpoint="http://127.0.0.1/api/v1/report", report_key="diyo_r",
                      allow_env=False)
        with mock.patch.object(self.reporter, "_host_metrics", return_value={}), \
                mock.patch.object(self.reporter.client, "post_report",
                                  side_effect=client.IntegrationUnavailable(
                                      "not loaded", 503, 90, code="integration_not_loaded")):
            wait = self.reporter._report_cycle(
                self.d, {"id": "x"}, "", 0, self.reporter._LoopState())
        self.assertEqual(wait, 90)
        status = settings.read_status(self.d)
        self.assertEqual(status["last_status"], 503)
        self.assertEqual(status["last_error"], "integration_not_loaded")

    def test_unknown_integration_waits_an_hour(self):
        settings.save(self.d, endpoint="http://127.0.0.1/api/v1/report", report_key="diyo_r",
                      allow_env=False)
        with mock.patch.object(self.reporter, "_host_metrics", return_value={}), \
                mock.patch.object(self.reporter.client, "post_report",
                                  side_effect=client.UnknownIntegration(
                                      "unknown", 422, code="unknown_integration")):
            wait = self.reporter._report_cycle(
                self.d, {"id": "x"}, "", 0, self.reporter._LoopState())
        self.assertEqual(wait, 3600)
        status = settings.read_status(self.d)
        self.assertEqual(status["last_status"], 422)
        self.assertEqual(status["last_error"], "unknown_integration")

    def test_control_poll_uses_a_long_wait(self):
        import control
        stop = mock.MagicMock()
        stop.is_set.side_effect = [False, True]
        seen = {}

        def get(url, key, **kwargs):
            seen["url"] = url
            seen["timeout"] = kwargs.get("timeout")
            return None

        cfg = {"commands_url": "https://o/api/v1/commands", "control_key": "diyo_c"}
        with mock.patch.object(control.client, "get_command", side_effect=get):
            control.run_loop(lambda: (cfg, ""), None, stop, interval=5)
        self.assertIn("wait=25s", seen["url"])
        self.assertGreaterEqual(seen["timeout"], 30)

    def test_recovery_sends_buffered_samples_once(self):
        settings.save(self.d, endpoint="http://127.0.0.1/api/v1/report", report_key="diyo_r",
                      allow_env=False)
        loop = self.reporter._LoopState()
        sent = []

        def post(_cfg, report):
            sent.append(json.loads(json.dumps(report)))
            if len(sent) <= 2:
                raise OSError("down")
            return 202, {}

        with mock.patch.object(self.reporter, "_host_metrics",
                               return_value={"cpu_percent": 12.0}), \
                mock.patch.object(self.reporter.client, "post_report", side_effect=post):
            for _ in range(4):
                self.reporter._report_cycle(self.d, {"id": "x"}, "", 0, loop)

        self.assertNotIn("samples", sent[0])
        self.assertEqual(len(sent[1]["samples"]), 1)
        self.assertEqual(len(sent[2]["samples"]), 2)
        self.assertEqual(sent[2]["samples"][0]["metrics"], {"cpu.percent": 12.0})
        self.assertNotIn("samples", sent[3])


if __name__ == "__main__":
    unittest.main()


class TestRetryAction(unittest.TestCase):
    """The orchestrator.retry command cuts the reporter's backoff short."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def test_retry_command_wakes_the_reporter(self):
        wake = threading.Event()
        runner = control.Runner(self.d, wake)
        status, result, error, _ = runner.dispatch(
            {"action": "orchestrator.retry", "params": {}})
        self.assertEqual(status, "succeeded")
        self.assertEqual(result, {"retry": True})
        self.assertEqual(error, "")
        self.assertTrue(wake.is_set())

    def test_retry_without_wake_keeps_working(self):
        runner = control.Runner(self.d)
        status, _, _, _ = runner.dispatch(
            {"action": "orchestrator.retry", "params": {}})
        self.assertEqual(status, "succeeded")

    def test_control_unknown_integration_backs_off_one_minute(self):
        stop = threading.Event()
        waits = []

        def fake_wait(seconds):
            waits.append(seconds)
            stop.set()
            return None

        cfg = {"commands_url": "http://127.0.0.1/api/v1/commands",
               "control_key": "diyo_c", "ca": None}
        with mock.patch.object(control.client, "get_command",
                               side_effect=control.client.UnknownIntegration(
                                   "unknown", 422, code="unknown_integration")), \
                mock.patch.object(stop, "wait", side_effect=fake_wait):
            control.run_loop(lambda: (cfg, None), control.Runner(self.d), stop)
        self.assertEqual(waits, [60])

    def test_control_unloaded_integration_honours_retry_after(self):
        stop = threading.Event()
        waits = []

        def fake_wait(seconds):
            waits.append(seconds)
            stop.set()
            return None

        cfg = {"commands_url": "http://127.0.0.1/api/v1/commands",
               "control_key": "diyo_c", "ca": None}
        for retry_after, want in ((90, 90), (None, 60)):
            waits.clear()
            stop.clear()
            with self.subTest(retry_after=retry_after), \
                    mock.patch.object(control.client, "get_command",
                                      side_effect=control.client.IntegrationUnavailable(
                                          "not loaded", 503, retry_after,
                                          code="integration_not_loaded")), \
                    mock.patch.object(stop, "wait", side_effect=fake_wait):
                control.run_loop(lambda: (cfg, None), control.Runner(self.d), stop)
            self.assertEqual(waits, [want])

    def test_wait_or_wake_returns_early_and_clears(self):
        import reporter
        stop = threading.Event()
        wake = threading.Event()
        wake.set()
        started = time.monotonic()
        self.assertTrue(reporter._wait_or_wake(stop, wake, 3600))
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertFalse(wake.is_set())

    def test_wait_or_wake_stops_on_stop(self):
        import reporter
        stop = threading.Event()
        stop.set()
        self.assertFalse(reporter._wait_or_wake(stop, None, 5))
        wake = threading.Event()
        self.assertFalse(reporter._wait_or_wake(stop, wake, 5))

class SampleBufferTest(unittest.TestCase):
    def test_sampler_fills_and_drops_delivered(self):
        import reporter
        count = {"n": 0}

        def collect():
            count["n"] += 1
            return {
                "collected_at": "2026-01-01T00:00:00.%06dZ" % count["n"],
                "metrics": {"cpu.percent": float(count["n"])},
            }

        with mock.patch.object(reporter, "SAMPLE_INTERVAL", 0.01):
            buf = reporter._SampleBuffer()
            buf.start(collect)
            time.sleep(0.06)
            snap = buf.snapshot()
            self.assertTrue(snap)
            cutoff = snap[0]["collected_at"]
            buf.drop_through(cutoff)
            rest = buf.snapshot()
            buf.stop()
        self.assertTrue(all(s["collected_at"] > cutoff for s in rest))
