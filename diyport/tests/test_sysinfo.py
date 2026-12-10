# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 The DIY-Port project
"""sysinfo_server bind defaults and per-instance orchestrator settings."""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib import request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_ORCH = os.path.join(_ROOT, "stage6_orchestrator")
for _path in (_ROOT, _ORCH):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import sysinfo_server  # noqa: E402
import settings as orch_settings  # noqa: E402


class TestBindDefault(unittest.TestCase):
    def _bind(self, *argv):
        with mock.patch.object(sysinfo_server, "ThreadingHTTPServer") as server, \
                mock.patch.object(sys, "argv", ["sysinfo_server.py", *argv]):
            sysinfo_server.main()
        return server.call_args[0][0]

    def test_default_is_loopback(self):
        self.assertEqual(self._bind(), ("127.0.0.1", 8090))

    def test_explicit_lan_bind_is_kept(self):
        self.assertEqual(self._bind("--bind-ip", "0.0.0.0", "--port", "9000"),
                         ("0.0.0.0", 9000))


class TestStats(unittest.TestCase):
    def test_storage_uses_total_minus_available(self):
        st = type("Stat", (), {"f_frsize": 4096, "f_blocks": 100,
                               "f_bavail": 25, "f_bfree": 30})()
        with mock.patch.object(sysinfo_server.os, "statvfs", return_value=st):
            self.assertEqual(sysinfo_server._storage_stats(),
                             {"total_bytes": 409600, "used_bytes": 4096 * 75})

    def test_temperature_reads_thermal_zone(self):
        with tempfile.NamedTemporaryFile("w") as f:
            f.write("55500\n")
            f.flush()
            with mock.patch.object(sysinfo_server, "_thermal_zone_paths",
                                   return_value={"soc-thermal": f.name}):
                self.assertEqual(sysinfo_server._temp_c("soc-thermal"), 55.5)
                self.assertIsNone(sysinfo_server._temp_c("missing"))

    def test_runtime_age_handles_bad_snapshots(self):
        self.assertIsNone(sysinfo_server._runtime_age({}))
        self.assertIsNone(sysinfo_server._runtime_age({"written_at": "not a date"}))

    def test_web_stats_adds_storage_and_temperature_without_changing_base(self):
        base = {"cpu_percent": 10.0}
        with mock.patch.object(sysinfo_server, "collect_stats", return_value=dict(base)), \
                mock.patch.object(sysinfo_server, "_storage_stats",
                                   return_value={"total_bytes": 10, "used_bytes": 5}), \
                mock.patch.object(sysinfo_server, "_thermal_zone_paths",
                                   return_value={"soc-thermal": "x"}), \
                mock.patch.object(sysinfo_server, "_temp_c", return_value=55.0):
            stats = sysinfo_server.collect_web_stats()
        self.assertNotIn("storage", base)
        self.assertEqual(stats["cpu_percent"], 10.0)
        self.assertEqual(stats["cpu_temp_c"], 55.0)
        self.assertEqual(stats["temp"], 55.0)
        self.assertEqual(stats["storage"], {"total_bytes": 10, "used_bytes": 5})


class TestOrchestratorTargets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.default = os.path.join(self.d, "default")
        os.makedirs(self.default)
        with open(os.path.join(self.d, "adopt_state.json"), "w") as f:
            json.dump({"hosts": ["console.example:7442"], "token": "x"}, f)
        with open(os.path.join(self.d, "runtime.json"), "w") as f:
            json.dump({"written_at": "2026-12-03T12:00:00Z",
                       "cameras": {"cam-1": {"online": True}}}, f)
        orch_settings.save(self.d, endpoint="https://orch.example/api/v1/report",
                           report_key="diyo_report", control_key="",
                           interval=30, ca="", allow_env=False)

    def _targets(self):
        with mock.patch.object(sysinfo_server, "list_instances", return_value=[
                {"name": "main", "state_dir": self.d, "mode": "macvlan",
                 "running": True, "ip": "192.0.2.10"}]), \
                mock.patch.object(sysinfo_server.config, "default_state_dir",
                                  return_value=self.default):
            return sysinfo_server.orchestrator_targets()

    def test_registry_and_default_are_both_listed(self):
        targets = self._targets()
        by_name = {t["name"]: t for t in targets}
        self.assertEqual(set(by_name), {"main", "default"})
        main = by_name["main"]
        self.assertTrue(main["adopted"])
        self.assertEqual(main["console"], "console.example:7442")
        self.assertEqual((main["cameras"], main["cameras_online"]), (1, 1))
        self.assertEqual([c["id"] for c in main["camera_list"]], ["cam-1"])
        self.assertIsNotNone(main["runtime_age"])
        self.assertIn("firmware", main)
        self.assertTrue(main["device_id"])
        self.assertTrue(main["orchestrator"]["report_key_set"])
        self.assertNotIn("diyo_report", json.dumps(main))

    def test_target_state_dir(self):
        with mock.patch.object(sysinfo_server, "list_instances", return_value=[
                {"name": "main", "state_dir": self.d, "mode": "macvlan"}]), \
                mock.patch.object(sysinfo_server.config, "default_state_dir",
                                  return_value=self.default):
            self.assertEqual(sysinfo_server._target_state_dir("main"), self.d)
            self.assertIsNone(sysinfo_server._target_state_dir("missing"))

    def test_camera_names_come_from_the_orchestrator_status(self):
        with open(orch_settings.status_path(self.d), "w") as f:
            json.dump({"last_status": 202,
                       "camera_names": {"cam-1": "Front door"}}, f)
        targets = self._targets()
        main = [t for t in targets if t["name"] == "main"][0]
        self.assertEqual(main["camera_list"][0]["name"], "Front door")
        self.assertEqual(main["camera_list"][0]["id"], "cam-1")

    def test_camera_list_without_names_keeps_only_the_mac(self):
        out = sysinfo_server._camera_list({"cam-1": {"online": True}})
        self.assertEqual(out[0]["name"], "")
        self.assertEqual(out[0]["id"], "cam-1")


class TestSettingsHTTP(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.target = {"name": "main", "state_dir": self.d, "ip": "192.0.2.10"}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), sysinfo_server.Handler)
        self.server.daemon_threads = True
        self.patch = mock.patch.object(sysinfo_server, "orchestrator_targets",
                                       return_value=[self.target])
        self.patch.start()
        token_patch = mock.patch.object(sysinfo_server, "UI_TOKEN", "tok")
        token_patch.start()
        self.addCleanup(token_patch.stop)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_status_hides_local_paths_and_addresses(self):
        with request.urlopen(self.base + "/api/orchestrator", timeout=5) as r:
            data = json.load(r)
        blob = json.dumps(data)
        self.assertNotIn("state_dir", blob)
        self.assertNotIn("192.0.2.10", blob)

    def test_page_and_save_require_csrf(self):
        with request.urlopen(self.base + "/", timeout=5) as r:
            page = r.read()
        token = re.search(rb'name="csrf" content="([^"]+)"', page).group(1).decode()
        self.assertIn(b"diy-orchestrator", page)
        self.assertIn(b"Storage", page)
        self.assertIn(b"Temperature", page)
        self.assertIn(b"CPU cores", page)

        req = request.Request(self.base + "/api/orchestrator/main",
                              data=b"{}", method="POST",
                              headers={"Content-Type": "application/json"})
        with self.assertRaises(request.HTTPError) as ctx:
            request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)

        body = json.dumps({
            "endpoint": "https://orch.example/api/v1/report",
            "report_key": "diyo_report", "control_key": "", "interval": 30, "ca": "",
        }).encode()
        req = request.Request(self.base + "/api/orchestrator/main", data=body,
                              method="POST",
                              headers={"Content-Type": "application/json",
                                       "X-CSRF-Token": token, "X-UI-Token": "tok"})
        with request.urlopen(req, timeout=5) as r:
            out = json.load(r)
        self.assertTrue(out["ok"])
        self.assertTrue(out["summary"]["report_key_set"])
        self.assertNotIn("diyo_report", json.dumps(out))

    def test_save_accepts_a_non_loopback_client(self):
        # Containers and port forwards reach the server from a bridge address, not
        # loopback; the CSRF and access tokens are the gates.
        token = sysinfo_server._new_token()
        body = json.dumps({
            "endpoint": "https://orch.example/api/v1/report",
            "report_key": "diyo_report", "control_key": "", "interval": 30, "ca": "",
        }).encode()
        handler = object.__new__(sysinfo_server.Handler)
        handler.path = "/api/orchestrator/main"
        handler.headers = {"X-CSRF-Token": token, "X-UI-Token": "tok",
                           "Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        handler.client_address = ("192.0.2.50", 4321)
        handler.send_response = mock.Mock()
        handler.send_header = mock.Mock()
        handler.end_headers = mock.Mock()

        handler.do_POST()

        handler.send_response.assert_called_once_with(200)
        out = json.loads(handler.wfile.getvalue())
        self.assertTrue(out["ok"])
        self.assertTrue(out["summary"]["report_key_set"])



class TestRequestGates(unittest.TestCase):
    """Regression tests for the 2026-12-04 review: host, origin, auth, CSRF, cache."""

    def test_host_allowed(self):
        with mock.patch.object(sysinfo_server.socket, "gethostname", return_value="orangepi"), \
                mock.patch.dict(os.environ, {"DIY_WEBUI_ALLOWED_HOSTS": "port.lan"}):
            for host in (None, "10.10.10.185:8090", "127.0.0.1", "[::1]:8090", "localhost:8090",
                         "orangepi:8090", "orangepi.local", "PORT.lan:8090"):
                self.assertTrue(sysinfo_server.host_allowed(host), host)
            for host in ("", "evil.example", "evil.example:8090", "10.10.10.185.evil.example"):
                self.assertFalse(sysinfo_server.host_allowed(host), host)

    def test_origin_allowed(self):
        ok = sysinfo_server.origin_allowed
        self.assertTrue(ok(None, "10.0.0.2:8090"))
        self.assertTrue(ok("http://10.0.0.2:8090", "10.0.0.2:8090"))
        self.assertFalse(ok("http://evil.example", "10.0.0.2:8090"))
        self.assertFalse(ok("http://10.0.0.2:9999", "10.0.0.2:8090"))
        self.assertFalse(ok("null", "10.0.0.2:8090"))

    def test_auth_ok(self):
        import base64
        good = "Basic " + base64.b64encode(b"any:s3cret").decode()
        bad = "Basic " + base64.b64encode(b"any:wrong").decode()
        self.assertTrue(sysinfo_server.auth_ok(None, password=""))
        self.assertTrue(sysinfo_server.auth_ok(good, password="s3cret"))
        self.assertFalse(sysinfo_server.auth_ok(bad, password="s3cret"))
        self.assertFalse(sysinfo_server.auth_ok(None, password="s3cret"))
        self.assertFalse(sysinfo_server.auth_ok("Basic !!!", password="s3cret"))

    def test_csrf_eviction_keeps_the_newest_tokens(self):
        with mock.patch.object(sysinfo_server, "CSRF_TOKENS",
                               sysinfo_server.collections.OrderedDict()):
            first = sysinfo_server._new_token()
            tokens = [sysinfo_server._new_token() for _ in range(sysinfo_server.CSRF_MAX_TOKENS)]
            self.assertFalse(sysinfo_server._check_token(first))
            self.assertTrue(sysinfo_server._check_token(tokens[0]))
            self.assertTrue(sysinfo_server._check_token(tokens[-1]))
            self.assertFalse(sysinfo_server._check_token(""))

    def test_instance_list_is_cached_and_invalidated(self):
        runs = []

        def run():
            runs.append(1)
            return [{"name": "main"}]

        sysinfo_server._invalidate_instances()
        self.addCleanup(sysinfo_server._invalidate_instances)
        with mock.patch.object(sysinfo_server, "_run_list_instances", side_effect=run):
            sysinfo_server.list_instances()
            data = sysinfo_server.list_instances()
            data[0]["name"] = "mutated"
            self.assertEqual(sysinfo_server.list_instances()[0]["name"], "main")
            self.assertEqual(len(runs), 1)
            sysinfo_server._invalidate_instances()
            sysinfo_server.list_instances()
            self.assertEqual(len(runs), 2)

    def test_instance_subprocess_gets_double_dash(self):
        proc = mock.Mock(returncode=0, stdout="{}", stderr="")
        with mock.patch.object(sysinfo_server.subprocess, "run", return_value=proc) as run:
            sysinfo_server.create_instance("lab")
            sysinfo_server.destroy_instance("lab")
        self.assertEqual(run.call_args_list[0].args[0][-3:], ["create", "--", "lab"])
        self.assertEqual(run.call_args_list[1].args[0][-3:], ["destroy", "--", "lab"])


class TestGatesHTTP(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), sysinfo_server.Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        patch = mock.patch.object(sysinfo_server, "orchestrator_targets", return_value=[])
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _code(self, req):
        try:
            with request.urlopen(req, timeout=5) as r:
                return r.status
        except request.HTTPError as e:
            return e.code

    def test_rebound_host_is_refused(self):
        req = request.Request(self.base + "/", headers={"Host": "evil.example"})
        self.assertEqual(self._code(req), 421)

    def test_cross_origin_post_is_refused_even_with_a_token(self):
        token = sysinfo_server._new_token()
        req = request.Request(self.base + "/api/orchestrator/main", data=b"{}", method="POST",
                              headers={"X-CSRF-Token": token,
                                       "Origin": "http://evil.example"})
        self.assertEqual(self._code(req), 403)

    def test_password_is_enforced_when_set(self):
        import base64
        with mock.patch.object(sysinfo_server, "WEBUI_PASSWORD", "s3cret"):
            self.assertEqual(self._code(request.Request(self.base + "/api/orchestrator")), 401)
            auth = "Basic " + base64.b64encode(b"admin:s3cret").decode()
            req = request.Request(self.base + "/api/orchestrator",
                                  headers={"Authorization": auth})
            self.assertEqual(self._code(req), 200)


class TestConsoleHTTP(unittest.TestCase):
    """The five-view console API: status, env, restart, logs, test, activity."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.env_file = os.path.join(self.d, "diyport.env")
        with open(os.path.join(self.d, "runtime.json"), "w") as f:
            json.dump({"written_at": "2026-12-05T12:00:00Z", "cameras": {
                "cam-1": {"online": True, "fps": 10, "inference_ms": 20,
                          "detections": {"person": 2}, "plates_read": 1,
                          "faces_matched": 0}}}, f)
        orch_settings.save(self.d, endpoint="https://orch.example/api/v1/report",
                           report_key="diyo_report", control_key="",
                           interval=30, ca="", allow_env=False)
        camera_list = [{"id": "cam-1", "name": "Front", "online": True, "fps": 10,
                        "inference_ms": 20, "frames": 100,
                        "detections": {"person": 2}, "plates_read": 1,
                        "faces_matched": 0}]
        self.target = {
            "name": "main", "state_dir": self.d, "mode": "macvlan", "running": True,
            "ip": "192.0.2.10", "device_id": "dev", "firmware": "5.1",
            "hostname": "diyport", "adopted": True,
            "console": "console.example:7442", "cameras": 1, "cameras_online": 1,
            "camera_list": camera_list, "runtime_age": 5,
            "orchestrator": orch_settings.summary(self.d, allow_env=False),
            "last": orch_settings.read_status(self.d),
        }
        self.patches = [
            mock.patch.object(sysinfo_server, "orchestrator_targets",
                              return_value=[self.target]),
            mock.patch.object(sysinfo_server, "UI_TOKEN", "tok"),
            mock.patch.object(sysinfo_server, "WEBUI_PASSWORD", None),
            mock.patch.object(sysinfo_server.targets, "detect", return_value={
                "kind": "standalone", "label": "Standalone", "env_file": self.env_file,
                "env_writable": True, "restart": "manual", "note": "",
                "unit": "", "instance": "main"}),
            mock.patch.object(sysinfo_server.targets, "service_rows", return_value=[]),
            mock.patch.object(sysinfo_server, "collect_web_stats",
                              return_value={"cpu_percent": 1.0}),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), sysinfo_server.Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.csrf = sysinfo_server._new_token()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def _get(self, path, token=None):
        headers = {"X-UI-Token": token} if token else {}
        req = request.Request(self.base + path, headers=headers)
        try:
            with request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except request.HTTPError as e:
            return e.code, json.load(e)

    def _post(self, path, body, token="tok"):
        headers = {"Content-Type": "application/json", "X-CSRF-Token": self.csrf}
        if token:
            headers["X-UI-Token"] = token
        req = request.Request(self.base + path, data=json.dumps(body).encode(),
                              method="POST", headers=headers)
        try:
            with request.urlopen(req, timeout=5) as r:
                return r.status, json.load(r)
        except request.HTTPError as e:
            return e.code, json.load(e)

    def test_status(self):
        code, data = self._get("/api/status?instance=main")
        self.assertEqual(code, 200)
        self.assertEqual(data["instance"]["name"], "main")
        self.assertEqual(data["target"]["kind"], "standalone")
        self.assertIn("detector", [m["id"] for m in data["modules"]])
        self.assertEqual(data["cameras"][0]["detections"]["person"], 2)
        self.assertEqual(data["totals"]["plates_read"], 1)

    def test_status_unknown_instance(self):
        code, _ = self._get("/api/status?instance=nope")
        self.assertEqual(code, 404)

    def test_env_requires_token(self):
        code, _ = self._post("/api/env",
                             {"instance": "main",
                              "values": {"AIPORT_FACE_THRESH": "0.9"}}, token="")
        self.assertEqual(code, 401)

    def test_env_saves_and_validates(self):
        code, data = self._post("/api/env", {
            "instance": "main", "values": {"AIPORT_FACE_THRESH": "0.9"}})
        self.assertEqual(code, 200)
        self.assertEqual(data["changed"], ["AIPORT_FACE_THRESH"])
        with open(self.env_file) as f:
            self.assertIn("AIPORT_FACE_THRESH=0.9", f.read())
        self.assertEqual(os.stat(self.env_file).st_mode & 0o777, 0o600)
        code, data = self._post("/api/env", {
            "instance": "main", "values": {"AIPORT_NOT_REAL": "1"}})
        self.assertEqual(code, 400)
        self.assertIn("unknown", data["error"])

    def test_restart(self):
        with mock.patch.object(sysinfo_server.targets, "restart", return_value={
                "ok": True, "scheduled": False, "message": "saved"}):
            code, data = self._post("/api/restart", {"instance": "main"})
        self.assertEqual(code, 200)
        self.assertEqual(data["restart"]["message"], "saved")

    def test_logs_need_a_token(self):
        code, _ = self._get("/api/logs?instance=main&name=instance")
        self.assertEqual(code, 401)
        with mock.patch.object(sysinfo_server.targets, "logs", return_value={
                "ok": True, "text": "line", "source": "test"}):
            code, data = self._get("/api/logs?instance=main&name=instance", token="tok")
        self.assertEqual(code, 200)
        self.assertEqual(data["text"], "line")

    def test_management_posts_require_the_token(self):
        paths = ("/api/instances/create", "/api/instances/destroy",
                 "/api/orchestrator/main", "/api/orchestrator/main/clear",
                 "/api/orchestrator/main/retry")
        saved = orch_settings.summary(self.d, allow_env=False)
        with mock.patch.object(sysinfo_server, "create_instance") as create, \
                mock.patch.object(sysinfo_server, "destroy_instance") as destroy:
            for path in paths:
                for token in ("", "wrong"):
                    code, _ = self._post(path, {
                        "name": "lab", "endpoint": "https://other.example/api/v1/report",
                        "report_key": "diyo_other"}, token=token)
                    self.assertEqual(code, 401, (path, token))
            with mock.patch.object(sysinfo_server, "UI_TOKEN", ""):
                for path in paths:
                    self.assertEqual(self._post(path, {"name": "lab"})[0], 503, path)
        create.assert_not_called()
        destroy.assert_not_called()
        self.assertEqual(orch_settings.summary(self.d, allow_env=False), saved)
        self.assertFalse(os.path.exists(orch_settings.retry_path(self.d)))

    def test_activity_clear(self):
        sysinfo_server.activity.record(self.d, "detections")
        code, _ = self._post("/api/activity/clear", {"instance": "main"})
        self.assertEqual(code, 200)
        self.assertFalse(os.path.exists(os.path.join(self.d, "activity.jsonl")))

    def test_path_test(self):
        with mock.patch.object(sysinfo_server.targets, "test_path", return_value={
                "ok": True, "kind": "file", "size": 1}):
            code, data = self._post("/api/test", {
                "instance": "main", "kind": "path", "value": "/tmp/x"})
        self.assertEqual(code, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["kind"], "file")


if __name__ == "__main__":
    unittest.main()


class TestRetryRoute(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.default = os.path.join(self.tmp.name, "default-state")

    def test_post_retry_creates_the_flag_file(self):
        with mock.patch.object(sysinfo_server, "list_instances", return_value=[
                {"name": "main", "state_dir": self.d, "mode": "macvlan"}]), \
                mock.patch.object(sysinfo_server.config, "default_state_dir",
                                  return_value=self.default), \
                mock.patch.object(sysinfo_server, "UI_TOKEN", "tok"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), sysinfo_server.Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            self.addCleanup(server.server_close)
            url = (f"http://127.0.0.1:{server.server_address[1]}"
                   "/api/orchestrator/main/retry")
            req = request.Request(url, data=b"{}", method="POST", headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": sysinfo_server._new_token(),
                "X-UI-Token": "tok",
            })
            with request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read())
                self.assertEqual(resp.status, 200)
            self.assertEqual(body, {"ok": True})
            self.assertTrue(os.path.exists(orch_settings.retry_path(self.d)))

    def test_reporter_consumes_the_flag_file(self):
        import reporter
        orch_settings.request_retry(self.d)
        stop = threading.Event()
        wake = threading.Event()
        started = time.monotonic()
        self.assertTrue(reporter._wait_or_wake(stop, wake, 3600, self.d))
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertFalse(os.path.exists(orch_settings.retry_path(self.d)))

    def test_report_loop_runs_a_cycle_before_its_first_wait(self):
        import reporter
        order = []
        stop = threading.Event()

        def fake_cycle(*a, **k):
            order.append("cycle")
            stop.set()
            return 1

        def fake_wait(stop, wake, seconds, state_dir=None):
            order.append("wait")
            return False

        with mock.patch.object(reporter, "_report_cycle", side_effect=fake_cycle), \
                mock.patch.object(reporter, "_wait_or_wake", side_effect=fake_wait):
            reporter.report_loop(self.d, {}, "", 0, stop)
        self.assertEqual(order[0], "cycle")
