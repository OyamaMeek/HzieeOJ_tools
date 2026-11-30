import json
import shutil
import subprocess
import unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit


ROOT = Path(__file__).resolve().parents[1]


class TrainingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path == "/login":
            body = """<form method="post" action="/login">
                <input name="username" type="text"><input name="password" type="password">
                <a onclick="this.closest('form').submit()">登 录</a></form>"""
        elif path == "/taskDetail":
            body = '<div><div><span>第一题</span></div><div id="w-e-textarea-1">题面正文</div></div>'
        elif path == "/dashboard":
            body = "<h1>首页</h1>"
        elif (
            path == "/dashboard/myProject" and url.query == "courseId=123"
            and self.headers.get("Cookie") == "session=training"
        ):
            body = """<div><span>U12 测试单元</span><div><span>进度</span><span>0/1</span></div>
                <table><tr><td>1</td><td>第一题</td>
                <td><a onclick="window.open('/taskDetail')">开始任务</a></td></tr></table></div>"""
        else:
            self.send_response(302)
            self.send_header("Location", self.server.login_url)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def do_POST(self):
        fields = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode("ascii"))
        self.server.submissions.append(fields)
        self.send_response(303)
        self.send_header("Location", "/dashboard" if fields == self.server.credentials else "/login")
        if fields == self.server.credentials:
            self.send_header("Set-Cookie", "session=training; Path=/")
        self.end_headers()

    def log_message(self, format, *args):
        pass


class LauncherTest(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / ".work"
        scratch.mkdir(exist_ok=True)
        work = TemporaryDirectory(prefix="启动配置 ", dir=scratch)
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        for name in ("run.command", "export_assignments.py"):
            shutil.copy2(ROOT / name, self.work / name)
        (self.work / ".venv").symlink_to(ROOT / ".venv", target_is_directory=True)

    def run_launcher(self, *args, input=""):
        launcher = self.work / "run.command"
        self.assertTrue(launcher.is_file(), "缺少一键启动入口 run.command")
        return subprocess.run(
            [str(launcher), *args],
            cwd=ROOT.parent,
            input=input,
            capture_output=True,
            text=True,
            timeout=30,
        )

    def test_help_from_another_working_directory(self):
        result = self.run_launcher("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--course-url", result.stdout)
        self.assertIn("--unit", result.stdout)

    def test_forwards_arguments_and_preserves_error_exit_code(self):
        (self.work / "config.local.json").write_text("{", encoding="utf-8")
        scratch = ROOT / ".work"
        scratch.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="作业 目录 ", dir=scratch) as work:
            result = self.run_launcher(
                work,
                "--course-url", "https://training.example/dashboard/myProject?courseId=123",
                "--unit", "0",
            )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("单元号必须为正整数", result.stderr)

    def test_prompts_for_directory_and_course_url(self):
        result = self.run_launcher(input=f"{ROOT}\nhttps://training.example/\n")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("请提供包含 courseId 的课程列表地址", result.stderr)

    def test_stops_when_interactive_input_is_incomplete(self):
        result = self.run_launcher()
        self.assertNotEqual(result.returncode, 0)

    def test_reads_configured_directory_without_prompting_for_it(self):
        assignments = self.work / "不存在的 作业目录"
        (self.work / "config.local.json").write_text(
            json.dumps({"assignments": str(assignments)}, ensure_ascii=False), encoding="utf-8"
        )
        result = self.run_launcher(
            input="https://training.example/dashboard/myProject?courseId=123\n"
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"作业目录不存在：{assignments}", result.stderr)

    def test_rejects_invalid_configured_directory(self):
        for config in ([], {}, {"assignments": ""}, {"assignments": 7}, {"assignments": "relative"}):
            with self.subTest(config=config):
                (self.work / "config.local.json").write_text(json.dumps(config), encoding="utf-8")
                result = self.run_launcher()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("assignments 必须为作业目录的绝对路径", result.stderr)

    def test_rejects_malformed_json(self):
        (self.work / "config.local.json").write_text("{", encoding="utf-8")
        result = self.run_launcher()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("JSONDecodeError", result.stderr)

    def test_reads_configured_course_url_without_prompting(self):
        assignments = self.work / "不存在的 作业目录"
        (self.work / "config.local.json").write_text(json.dumps({
            "assignments": str(assignments),
            "course_url": "https://training.example/dashboard/myProject?courseId=123",
        }), encoding="utf-8")
        result = self.run_launcher()
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(f"作业目录不存在：{assignments}", result.stderr)

    def test_rejects_invalid_configured_course_url(self):
        for course_url in (None, 123, "", "https://training.example/"):
            with self.subTest(course_url=course_url):
                (self.work / "config.local.json").write_text(json.dumps({
                    "assignments": str(self.work),
                    "course_url": course_url,
                }), encoding="utf-8")
                result = self.run_launcher()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("课程", result.stderr)

    def test_automatically_logs_in_and_exports_configured_course(self):
        server = self.start_training_server()
        origin = f"http://127.0.0.1:{server.server_port}"
        self.write_login_config(origin)

        result = self.run_launcher()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(server.submissions, [server.credentials])
        exported = self.work / f"12-{date.today():%y%m%d}" / "1.py"
        self.assertEqual(exported.read_text(encoding="utf-8"), "# 第一题\n# 题面正文\n")
        self.assertNotIn("fixture-password", result.stdout + result.stderr)

    def test_does_not_fill_credentials_on_redirect_to_another_origin(self):
        server = self.start_training_server()
        server.login_url = f"http://localhost:{server.server_port}/login"
        self.write_login_config(f"http://127.0.0.1:{server.server_port}")

        result = self.run_launcher()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("请在打开的 Chrome 中登录", result.stdout)
        self.assertEqual(server.submissions, [])

    def test_offers_manual_login_after_one_rejected_submission(self):
        server = self.start_training_server()
        origin = f"http://127.0.0.1:{server.server_port}"
        self.write_login_config(origin, password="rejected-password")

        result = self.run_launcher(str(self.work), "--course-url", f"{origin}/dashboard/myProject?courseId=123")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("自动登录未成功", result.stdout)
        self.assertIn("请在打开的 Chrome 中登录", result.stdout)
        self.assertEqual(server.submissions, [{"username": ["fixture-user"], "password": ["rejected-password"]}])
        self.assertNotIn("rejected-password", result.stdout + result.stderr)

    def test_rejects_partial_credentials_file_without_starting_the_browser(self):
        (self.work / "credentials.local.json").write_text(json.dumps({
            "origin": "https://training.example",
            "username": "fixture-user",
            "password": "",
        }), encoding="utf-8")

        result = self.run_launcher(
            str(self.work), "--course-url", "https://training.example/dashboard/myProject?courseId=123",
        )

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("credentials.local.json", result.stderr)
        self.assertIn("username 和 password", result.stderr)
        self.assertNotIn("fixture-user", result.stdout + result.stderr)

    def start_training_server(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), TrainingHandler)
        server.login_url = "/login"
        server.submissions = []
        server.credentials = {"username": ["fixture-user"], "password": ["fixture-password"]}
        thread = Thread(target=server.serve_forever, daemon=True)
        self.addCleanup(thread.join)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        thread.start()
        return server

    def write_login_config(self, origin, password="fixture-password"):
        (self.work / "config.local.json").write_text(json.dumps({
            "assignments": str(self.work),
            "course_url": f"{origin}/dashboard/myProject?courseId=123",
        }), encoding="utf-8")
        (self.work / "credentials.local.json").write_text(json.dumps({
            "origin": origin,
            "username": "fixture-user",
            "password": password,
        }), encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
