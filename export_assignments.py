import argparse
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, TimeoutError, expect, sync_playwright


UNIT_TITLE = re.compile(r"^U([0-9]+)")


def parse_course_url(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme in ("http", "https")
            and url.hostname
            and url.username is None
            and url.port != 0
            and url.path == "/dashboard/myProject"
            and parse_qs(url.query).get("courseId")
        ):
            return url
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("请提供包含 courseId 的课程列表地址")


def url_origin(url):
    default_port = 443 if url.scheme == "https" else 80
    return url.scheme, url.hostname, default_port if url.port is None else url.port


def read_credentials():
    path = Path(__file__).with_name("credentials.local.json")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        raise ValueError(f"{path.name} 必须是有效的 UTF-8 JSON 文件") from None
    if not isinstance(config, dict):
        raise ValueError(f"{path.name} 必须包含一个 JSON 对象")

    username = config.get("username", "")
    password = config.get("password", "")
    if username == password == "":
        return None
    if not isinstance(username, str) or not username.strip() or not isinstance(password, str) or not password:
        raise ValueError(f"{path.name} 中的 username 和 password 必须同时填写为非空字符串")

    origin = config.get("origin")
    if isinstance(origin, str):
        try:
            url = urlsplit(origin)
            if (
                url.scheme in ("http", "https") and url.hostname and url.username is None
                and url.port != 0 and url.path in ("", "/") and not url.query and not url.fragment
            ):
                return url_origin(url), username, password
        except ValueError:
            pass
    raise ValueError(f"{path.name} 中的 origin 必须是实训平台的来源地址（协议、主机和端口）")


def try_automatic_login(page, course_url, unit_titles, credentials):
    if credentials is None:
        return False
    trusted_origin, username, password = credentials
    login_url = urlsplit(page.url)
    if login_url.path != "/login" or url_origin(login_url) != trusted_origin or url_origin(course_url) != trusted_origin:
        return False

    try:
        page.locator('input[type="text"]').fill(username, timeout=5000)
        page.locator('input[type="password"]').fill(password, timeout=5000)
        page.locator("a").filter(has_text=re.compile(r"^\s*登\s*录\s*$")).click(timeout=5000)
        page.wait_for_url(
            lambda value: url_origin(urlsplit(value)) == trusted_origin and urlsplit(value).path != "/login",
            wait_until="domcontentloaded",
            timeout=10000,
        )
        page.goto(course_url.geturl(), wait_until="domcontentloaded")
        unit_titles.first.wait_for(timeout=5000)
    except Error:
        print("自动登录未成功。", flush=True)
        return False
    return True


def write_problem(target, title, body):
    lines = [
        f"# {line[start:start + 33]}"
        for line in [title, *body.splitlines()]
        if line.strip()
        for start in range(0, len(line), 33)
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        output = target.open("x", encoding="utf-8")
    except FileExistsError:
        return False
    try:
        with output:
            output.write("\n".join(lines) + "\n")
    except OSError:
        target.unlink()
        raise
    return True


def select_unit(titles, requested):
    units = {}
    for title in titles:
        title = title.strip()
        match = UNIT_TITLE.match(title)
        if match:
            units[int(match[1])] = title
    if not units:
        raise ValueError("课程列表没有可读取的 U 单元")
    unit = max(units) if requested is None else requested
    if unit not in units:
        raise ValueError(f"课程列表中没有 U{unit:02d}")
    return unit, units[unit]


def export_unit(page, course_url, requested, assignments, credentials=None):
    origin = course_url._replace(path="", query="", fragment="").geturl()
    detail_url = re.compile(rf"^{re.escape(origin)}/taskDetail(?:[?#]|$)", re.IGNORECASE)
    unit_titles = page.get_by_text(UNIT_TITLE)
    page.goto(course_url.geturl(), wait_until="domcontentloaded")
    try:
        unit_titles.first.wait_for(timeout=5000)
    except TimeoutError:
        if not try_automatic_login(page, course_url, unit_titles, credentials):
            input("请在打开的 Chrome 中登录，并确认课程可以访问。完成后按回车继续：")
            page.goto(course_url.geturl(), wait_until="domcontentloaded")
            unit_titles.first.wait_for()

    unit, unit_name = select_unit(unit_titles.all_inner_texts(), requested)
    destination = assignments / f"{unit}-{date.today():%y%m%d}"
    print(f"正在导出 {unit_name}", flush=True)
    unit_title = page.get_by_text(unit_name, exact=True)
    card = unit_title.locator("xpath=ancestor::div[.//tr][1]")
    progress = card.get_by_text("进度", exact=True).locator("xpath=following-sibling::span[1]")
    progress = progress.filter(has_text=re.compile(r"^\s*[0-9]+\s*/\s*[0-9]+\s*$"))
    total = int(progress.inner_text(timeout=15000).split("/", 1)[1])
    task_rows = card.locator("tr:has(> td + td)")
    try:
        expect(task_rows).to_have_count(total, timeout=15000)
    except AssertionError as error:
        raise ValueError(f"U{unit:02d} 的题目列表应有 {total} 题，实际载入 {task_rows.count()} 题") from error

    rows = []
    for row in task_rows.all():
        cells = row.locator("td")
        number = cells.nth(0).inner_text().strip()
        if re.fullmatch(r"[1-9][0-9]*", number):
            title = cells.nth(1).inner_text().strip()
            rows.append((int(number), title, row))
    if not rows or [number for number, _, _ in rows] != list(range(1, total + 1)):
        raise ValueError(f"U{unit:02d} 的题目序号缺失或不连续")

    created = 0
    for number, title, row in rows:
        target = destination / f"{number}.py"
        if target.is_file():
            print(f"已保留 {target.name}  {title}", flush=True)
            continue

        print(f"正在读取第 {number} 题  {title}", flush=True)
        action = row.locator("a").filter(has_text=re.compile(r"^\s*(开始任务|查看)\s*$"))
        with page.expect_popup() as popup_event:
            action.click()
        popup = popup_event.value
        try:
            popup.wait_for_url(detail_url)
            heading = popup.get_by_text(title, exact=True)
            heading.wait_for()
            body = heading.locator("xpath=../..").locator('[id^="w-e-textarea-"]')
            expect(body).to_have_text(re.compile(r"[^\s\u200b\ufeff]"), use_inner_text=True, timeout=15000)
            saved = write_problem(target, title, body.inner_text().strip("\r\n"))
        finally:
            popup.close()

        created += saved
        print(f"{'已生成' if saved else '已保留'} {target.name}", flush=True)
    print(f"共 {len(rows)} 题，新增 {created} 个，保留 {len(rows) - created} 个。目录：{destination}")


def main():
    parser = argparse.ArgumentParser(description="将实训题面导出为 Python 文件头注释")
    parser.add_argument("assignments", type=Path, help="PyCharm 项目的 assignments 目录")
    parser.add_argument("--course-url", required=True, type=parse_course_url, help="实训平台的「我的实训」课程列表地址")
    parser.add_argument("--unit", type=int, help="指定实训单元号，默认读取编号最大的 U 单元")
    args = parser.parse_args()
    if args.unit is not None and args.unit < 1:
        parser.error("单元号必须为正整数")
    if not args.assignments.is_dir():
        parser.error(f"作业目录不存在：{args.assignments}")

    try:
        credentials = read_credentials()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=False)
            try:
                export_unit(browser.new_page(), args.course_url, args.unit, args.assignments.resolve(), credentials)
            finally:
                browser.close()
    except (Error, OSError, ValueError, EOFError) as error:
        parser.exit(1, f"导出中止：{error}\n")


if __name__ == "__main__":
    main()
