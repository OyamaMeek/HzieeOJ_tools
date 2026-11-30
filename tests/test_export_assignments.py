import ast
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from export_assignments import export_unit, parse_course_url, select_unit, write_problem


class ExportAssignmentsTest(unittest.TestCase):
    def test_accepts_course_url(self):
        url = "https://training.example/dashboard/myProject?courseId=123"
        self.assertEqual(parse_course_url(url).geturl(), url)

    def test_rejects_invalid_course_url_before_launching_browser(self):
        result = subprocess.run(
            [sys.executable, "export_assignments.py", ".", "--course-url", "https://training.example/"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("请提供包含 courseId 的课程列表地址", result.stderr)

    def test_selects_latest_unit_or_explicit_unit(self):
        titles = [
            "U10_单元十",
            "U01-单元一",
            "U03 - 单元三",
        ]
        self.assertEqual(select_unit(titles, None), (10, "U10_单元十"))
        self.assertEqual(select_unit(titles, 3), (3, "U03 - 单元三"))
        with self.assertRaisesRegex(ValueError, "U06"):
            select_unit(titles, 6)
        with self.assertRaisesRegex(ValueError, "没有.*单元"):
            select_unit([], None)

    def test_exports_complete_unit_and_reads_the_editor_in_the_problem_section(self):
        course_url = parse_course_url("https://training.example/dashboard/myProject?courseId=123")
        first_row = "<tr><td>1</td><td>第一题</td><td><a>查看</a></td></tr>"
        second_row = """<tr><td>2</td><td>第二题</td>
            <td><a onclick="window.open('/taskDetail')">开始任务</a></td></tr>"""
        case_inputs = [
            (
                "题目行延迟加载",
                f'''<script>
                setTimeout(() => document.querySelector('tbody').insertAdjacentHTML(
                    'beforeend', {second_row!r}), 1500);
                </script>''',
                '<div id="w-e-textarea-1" contenteditable="false">题面正文</div>',
                "",
            ),
            (
                "题面区域可编辑",
                second_row,
                '''<div id="w-e-textarea-1" contenteditable="true">&#xfeff;</div>
                <script>
                setTimeout(() => document.getElementById('w-e-textarea-1').textContent = '题面正文', 500);
                </script>''',
                '<div id="w-e-textarea-2" contenteditable="false">答题区内容</div>',
            ),
        ]
        scratch = Path(__file__).resolve().parents[1] / ".work"
        scratch.mkdir(exist_ok=True)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            try:
                for scenario, row_markup, editor, other_section in case_inputs:
                    with self.subTest(scenario=scenario), TemporaryDirectory(dir=scratch) as work:
                        assignments = Path(work)
                        page = browser.new_page()
                        try:
                            page.context.route(
                                "**/dashboard/myProject?*",
                                lambda route: route.fulfill(
                                    content_type="text/html; charset=utf-8",
                                    body=f"""<div><span>U12 测试单元</span>
                                    <div><span>进度</span><span>0/2</span></div>
                                    <table><tbody>{first_row}{row_markup}</tbody></table></div>""",
                                ),
                            )
                            page.context.route(
                                "**/taskDetail",
                                lambda route: route.fulfill(
                                    content_type="text/html; charset=utf-8",
                                    body=f"<div><div><span>第二题</span></div>{editor}</div>{other_section}",
                                ),
                            )
                            destination = assignments / f"12-{date.today():%y%m%d}"
                            destination.mkdir()
                            existing = destination / "1.py"
                            existing.write_text("answer = 42\n", encoding="utf-8")
                            export_unit(page, course_url, None, assignments)
                            self.assertEqual(sorted(p.name for p in destination.iterdir()), ["1.py", "2.py"])
                            self.assertEqual(existing.read_text(encoding="utf-8"), "answer = 42\n")
                            self.assertEqual(
                                (destination / "2.py").read_text(encoding="utf-8"), "# 第二题\n# 题面正文\n"
                            )
                        finally:
                            page.context.close()
            finally:
                browser.close()

    def test_writes_problem_comment_and_preserves_existing_file(self):
        title = "整数求和"
        body = "描述：求两个整数的和。\n\n样例输入：\n1\n \t\n  2\n样例输出：\n3"
        scratch = Path(__file__).resolve().parents[1] / ".work"
        scratch.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=scratch) as work:
            target = Path(work) / "5-270101" / "1.py"
            self.assertTrue(write_problem(target, title, body))
            contents = target.read_text(encoding="utf-8")
            self.assertEqual(
                contents,
                "# 整数求和\n# 描述：求两个整数的和。\n# 样例输入：\n# 1\n#   2\n# 样例输出：\n# 3\n",
            )
            self.assertEqual(ast.parse(contents).body, [])

            edited = contents + "\nanswer = 30\n"
            target.write_text(edited, encoding="utf-8")
            self.assertFalse(write_problem(target, title, body))
            self.assertEqual(target.read_text(encoding="utf-8"), edited)

    def test_wraps_title_and_body_to_35_characters_including_comment_prefix(self):
        title = "长标题" * 12
        body_lines = ["中" * 33, "a" * 34, "文A" * 33, "字" * 67, "  样例：" + "1  2\t" * 10]
        scratch = Path(__file__).resolve().parents[1] / ".work"
        scratch.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=scratch) as work:
            target = Path(work) / "1.py"
            self.assertTrue(write_problem(target, title, "\n\n".join(body_lines)))
            contents = target.read_text(encoding="utf-8")
            lines = contents.splitlines()
            self.assertTrue(all(line.startswith("# ") and len(line) <= 35 for line in lines))
            self.assertEqual(
                lines[:4],
                [f"# {title[:33]}", f"# {title[33:]}", f"# {body_lines[0]}", f"# {'a' * 33}"],
            )
            self.assertEqual("".join(line[2:] for line in lines), title + "".join(body_lines))
            self.assertEqual(ast.parse(contents).body, [])
