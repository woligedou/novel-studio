from __future__ import annotations

import concurrent.futures
import json
import os
import socket
import subprocess
import sys
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from tests.helpers import make_temp_dir, remove_tree

if os.name == "nt":
    import launch_studio as launcher


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class LauncherUnitTests(unittest.TestCase):
    def setUp(self):
        self.data = make_temp_dir()

    def tearDown(self):
        remove_tree(self.data)

    def info(self, script=None, data=None, extra=None):
        args = [sys.executable, str(script or launcher.ROOT / "run_backend.py"),
                "--host", "127.0.0.1", "--port", "8765", "--data-dir", str(data or self.data)]
        return {"executable": sys.executable, "command_line": subprocess.list2cmdline(args + (extra or []))}

    def test_empty_lock_is_initialized_only_after_exclusive_lock(self):
        operations = []
        original = launcher.msvcrt.locking

        def locking(fd, mode, length):
            if mode == launcher.msvcrt.LK_NBLCK:
                self.assertEqual((self.data / '.launcher.lock').stat().st_size, 0)
            operations.append(mode)
            return original(fd, mode, length)

        with mock.patch.object(launcher.msvcrt, 'locking', side_effect=locking):
            with launcher.launch_lock(self.data):
                self.assertEqual((self.data / '.launcher.lock').stat().st_size, 1)
        self.assertEqual((self.data / '.launcher.lock').read_bytes(), b'1')
        self.assertEqual(operations, [launcher.msvcrt.LK_NBLCK, launcher.msvcrt.LK_UNLCK])

    def test_parses_spaces_and_chinese_paths(self):
        args = [sys.executable, "E:\\我的 小说\\run_backend.py", "--data-dir", "E:\\我的 小说\\data"]
        self.assertEqual(launcher.split_command_line(subprocess.list2cmdline(args)), args)

    def test_owns_only_exact_absolute_script_and_data(self):
        self.assertTrue(launcher.owned_process(self.info(), launcher.ROOT, self.data, 8765))
        for info in (
            self.info(script=Path("run_backend.py")), self.info(script=Path("C:/other/run_backend.py")),
            self.info(data=Path("C:/other/data")), self.info(extra=["--data-dir", "C:/other/data"]),
        ):
            self.assertFalse(launcher.owned_process(info, launcher.ROOT, self.data, 8765))

    def test_refuses_to_stop_unrelated_process(self):
        with mock.patch.object(launcher, "powershell") as shell:
            with self.assertRaises(launcher.LauncherError):
                launcher.stop_owned_process(self.info(script=Path("C:/other/run_backend.py")),
                                            launcher.ROOT, self.data, 8765)
            shell.assert_not_called()

    def test_signature_detects_source_content_changes(self):
        source = self.data / "run_backend.py"
        source.write_text("# original", encoding="utf-8")
        before, _ = launcher.backend_signature(self.data)
        source.write_text("# changed", encoding="utf-8")
        after, _ = launcher.backend_signature(self.data)
        self.assertNotEqual(before, after)

    def test_frontend_direct_browser_does_not_inherit_pipes(self):
        browser = Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")
        with (mock.patch.object(launcher, "frontend_browser", return_value=browser),
              mock.patch.object(launcher.subprocess, "Popen") as spawn,
              mock.patch.object(launcher.webbrowser, "open") as shell):
            spawn.return_value.wait.return_value = 0
            launcher.open_frontend("http://127.0.0.1:8765")
            self.assertEqual(spawn.call_args.args[0],
                             [str(browser), "--new-window", "http://127.0.0.1:8765"])
            for stream in ("stdin", "stdout", "stderr"):
                self.assertEqual(spawn.call_args.kwargs[stream], subprocess.DEVNULL)
            shell.assert_not_called()

    def test_frontend_does_not_wait_for_browser_to_close(self):
        with (mock.patch.object(launcher, "frontend_browser", return_value=Path("C:/browser/msedge.exe")),
              mock.patch.object(launcher.subprocess, "Popen") as spawn,
              mock.patch.object(launcher.webbrowser, "open") as shell):
            spawn.return_value.wait.side_effect = subprocess.TimeoutExpired("browser", 1)
            launcher.open_frontend("http://127.0.0.1:8765")
            shell.assert_not_called()

    def test_frontend_unknown_browser_uses_system_default(self):
        with (mock.patch.object(launcher, "frontend_browser", return_value=None),
              mock.patch.object(launcher.subprocess, "Popen") as spawn,
              mock.patch.object(launcher.webbrowser, "open", return_value=True) as shell):
            launcher.open_frontend("http://127.0.0.1:8765")
            spawn.assert_not_called()
            shell.assert_called_once_with("http://127.0.0.1:8765", new=1)

    def test_frontend_failed_direct_launch_uses_system_default(self):
        with (mock.patch.object(launcher, "frontend_browser", return_value=Path("C:/browser/msedge.exe")),
              mock.patch.object(launcher.subprocess, "Popen", side_effect=OSError("missing")),
              mock.patch.object(launcher.webbrowser, "open", return_value=True) as shell):
            launcher.open_frontend("http://127.0.0.1:8765")
            shell.assert_called_once()

    def test_frontend_failure_reports_ready_backend_address(self):
        with (mock.patch.object(launcher, "frontend_browser", return_value=None),
              mock.patch.object(launcher.webbrowser, "open", return_value=False)):
            with self.assertRaisesRegex(launcher.LauncherError, "http://127.0.0.1:8765"):
                launcher.open_frontend("http://127.0.0.1:8765")

    def test_no_browser_flag_does_not_open_any_browser(self):
        with (mock.patch.object(sys, "argv", ["launch_studio.py", "--no-browser"]),
              mock.patch.object(launcher, "ensure_running", return_value={"pid": 123, "url": "http://127.0.0.1:8765"}),
              mock.patch.object(launcher, "open_frontend") as browser,
              mock.patch("builtins.print")):
            self.assertEqual(launcher.main(), 0)
            browser.assert_not_called()

    def test_frontend_default_browser_selection_requires_known_absolute_executable(self):
        # 不执行注册表内的其他参数；未知程序、相对路径都交给系统协议。
        for command in ('relative/msedge.exe %1', '"C:/other/unrecognized.exe" %1',
                        '"C:/missing/chrome.exe" %1'):
            with (mock.patch.object(launcher.winreg, "OpenKey"),
                  mock.patch.object(launcher.winreg, "QueryValueEx", side_effect=[("Test", 1), (command, 1)])):
                self.assertIsNone(launcher.frontend_browser())

    def test_missing_frontend_does_not_start_process(self):
        with mock.patch.object(launcher, "inspect_listener") as inspect:
            with self.assertRaisesRegex(launcher.LauncherError, "缺少前端"):
                launcher.ensure_running(root=self.data, data_dir=self.data / "data")
            inspect.assert_not_called()

    def test_valid_instance_reuse_does_not_require_process_visibility(self):
        state = {'pid':123,'created_ms':456,'signature':launcher.backend_signature(launcher.ROOT)[0],
                 'url':'http://127.0.0.1:8765','data_dir':str(self.data.resolve()),'instance_id':'a'*32}
        (self.data/'launcher-state.json').write_text(json.dumps(state),encoding='utf-8')
        def response(url):
            if url.endswith('/api/launcher-instance'): return 200, {'instance_id':'a'*32,'pid':123}
            if url.endswith('/api/health'): return 200, {'ok':True}
            return 405, {}
        with mock.patch.object(launcher,'probe',side_effect=response), mock.patch.object(launcher,'inspect_listener') as inspect:
            self.assertEqual(launcher.ensure_running(data_dir=self.data),state)
            inspect.assert_not_called()

    def test_mismatched_instance_cannot_bypass_process_identity(self):
        state = {'pid':123,'signature':launcher.backend_signature(launcher.ROOT)[0],
                 'url':'http://127.0.0.1:8765','data_dir':str(self.data.resolve()),'instance_id':'a'*32}
        (self.data/'launcher-state.json').write_text(json.dumps(state),encoding='utf-8')
        with mock.patch.object(launcher,'probe',return_value=(200,{'instance_id':'b'*32,'pid':123})), mock.patch.object(launcher,'inspect_listener',side_effect=launcher.LauncherError('身份不可见')):
            with self.assertRaisesRegex(launcher.LauncherError,'身份不可见'):
                launcher.ensure_running(data_dir=self.data)

    def test_instance_reuse_cannot_bypass_explicit_restart_identity_check(self):
        state = {'pid':123,'signature':launcher.backend_signature(launcher.ROOT)[0],
                 'url':'http://127.0.0.1:8765','data_dir':str(self.data.resolve()),'instance_id':'a'*32}
        (self.data/'launcher-state.json').write_text(json.dumps(state),encoding='utf-8')
        with mock.patch.object(launcher,'inspect_listener',side_effect=launcher.LauncherError('身份不可见')):
            with self.assertRaisesRegex(launcher.LauncherError,'身份不可见'):
                launcher.ensure_running(data_dir=self.data,restart=True)


@unittest.skipUnless(os.name == "nt", "Windows launcher")
class LauncherIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.data = make_temp_dir()
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        info = launcher.inspect_listener(self.port)
        if info and launcher.owned_process(info, launcher.ROOT, self.data, self.port):
            launcher.stop_owned_process(info, launcher.ROOT, self.data, self.port)
        remove_tree(self.data)

    def request(self, path, payload=None, method=None):
        req = urllib.request.Request(self.url + path,
                                     data=None if payload is None else json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method=method)
        with urllib.request.urlopen(req, timeout=5) as response:
            return json.load(response)

    def launch(self, **kwargs):
        return launcher.ensure_running(data_dir=self.data, port=self.port, **kwargs)

    def test_cold_start_reuse_update_restart_and_data_preservation(self):
        first = self.launch()
        self.assertEqual(launcher.probe(self.url + "/api/settings/ai/models")[0], 405)
        project = self.request("/api/projects", {"title": "启动器保留测试"})
        settings = self.request("/api/settings/ai", {
            "base_url": "https://unit-test.invalid/v1", "model": "test-model",
            "api_key": "launcher-test-key", "mode": "remote",
        }, method="PUT")
        self.assertEqual(first["pid"], self.launch()["pid"])
        with mock.patch.object(launcher, "backend_signature", return_value=("updated-build", 0)):
            with self.assertRaisesRegex(launcher.LauncherError, "已取消重启"):
                self.launch(confirm=lambda: False)
            self.assertEqual(launcher.inspect_listener(self.port)["pid"], first["pid"])
            second = self.launch(confirm=lambda: True)
        self.assertNotEqual(first["pid"], second["pid"])
        projects = self.request("/api/projects")["projects"]
        self.assertIn(project["id"], [item["id"] for item in projects])
        self.assertEqual(self.request("/api/settings/ai"), settings)
        self.assertNotIn("api_key", json.loads((self.data / "launcher-state.json").read_text(encoding="utf-8")))

    def test_simultaneous_double_clicks_share_one_backend(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.launch(), range(2)))
        self.assertEqual(results[0]["pid"], results[1]["pid"])

    def test_unrelated_port_occupant_is_not_stopped(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"unrelated")
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            with self.assertRaisesRegex(launcher.LauncherError, "其他程序"):
                self.launch()
            with urllib.request.urlopen(self.url, timeout=2) as response:
                self.assertEqual(response.read(), b"unrelated")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
