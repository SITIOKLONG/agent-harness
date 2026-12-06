"""Read-only Chromium journey for a single project on a fixed dashboard origin."""
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit

from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import sync_playwright


class AuditUnavailable(RuntimeError):
    pass


def browser_origin(url: str) -> tuple:
    split = urlsplit(url)
    if split.scheme not in {"http", "https"} or not split.hostname or split.username is not None:
        raise AuditUnavailable("invalid_origin")
    return split.scheme, split.hostname, split.port or (443 if split.scheme == "https" else 80)


def review(origin, project, profile_dir):
    checks = []
    here = browser_origin(origin)
    if urlsplit(origin).path not in ("", "/") or urlsplit(origin).query or urlsplit(origin).fragment:
        raise AuditUnavailable("invalid_origin")
    project_path = "/p/" + project

    def is_project(url):
        return browser_origin(url) == here and unquote(urlsplit(url).path).rstrip("/") == project_path

    def record(key, passed):
        checks.append({"key": key, "passed": bool(passed)})

    credentials = {
        "username": os.environ.pop("DASHBOARD_USER"), "password": os.environ.pop("DASHBOARD_PASSWORD"),
        "origin": origin,
    }
    with sync_playwright() as engine, tempfile.TemporaryDirectory(dir=profile_dir) as profile:
        with engine.chromium.launch_persistent_context(
            profile, executable_path=os.environ.get("CHROMIUM_BIN", "/snap/bin/chromium"),
            http_credentials=credentials, viewport={"width": 1280, "height": 900},
            service_workers="block", accept_downloads=False,
            args=["--disable-dev-shm-usage"], chromium_sandbox=True,
        ) as browser:
            def allow_read(route):
                try:
                    allowed = route.request.method in {"GET", "HEAD"} and browser_origin(route.request.url) == here
                except (ValueError, AuditUnavailable):
                    allowed = False
                if allowed:
                    route.continue_()
                else:
                    route.abort()

            browser.route("**/*", allow_read)
            browser.route_web_socket("**/*", lambda connection: connection.close(code=1008, reason="read only"))

            def fetch(path):
                response = browser.request.get(origin + path, max_redirects=0, timeout=7000)
                if response.status != 200:
                    raise AuditUnavailable("http_error")
                body = response.json()
                if not isinstance(body, dict):
                    raise AuditUnavailable("invalid_response")
                return body

            health = fetch("/api/health")
            revision = health.get("release_ref", "")
            if health.get("ok") is not True or not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                raise AuditUnavailable("invalid_release")
            page = browser.new_page()
            page.set_default_timeout(7000)
            page.goto(origin, wait_until="domcontentloaded")
            cards = page.locator(".portfolio-card")
            cards.first.wait_for()
            links = cards.filter(has=page.get_by_role("heading", name=project, exact=True)).get_by_role(
                "link", name="Open Fleet topology",
            )
            local = [link for link in links.all() if is_project(urljoin(origin, link.get_attribute("href") or "/"))]
            record("discover", len(local) == 1)
            if len(local) == 1:
                local[0].click()
            else:
                page.goto(origin + "/p/" + quote(project, safe=""), wait_until="domcontentloaded")
            if not is_project(page.url):
                raise AuditUnavailable("wrong_project")
            graph = page.locator("#fleet-topology")
            graph.wait_for()
            seats = graph.locator("button[data-seat-role]")
            seats.first.wait_for()
            record("focus", page.locator(".fleet-topology").count() == 1 and
                   page.locator("#task-queue, #deployment, #policy-evolution, .run-view").count() == 0)
            roster = fetch("/api/projects/" + quote(project, safe="") + "/agents")
            if roster.get("project") != project or not isinstance(roster.get("slots"), list):
                raise AuditUnavailable("wrong_project")
            expected = sorted(slot["name"] for slot in roster["slots"] if slot.get("project") == project)
            labels = seats.evaluate_all("(buttons) => buttons.map(b => b.dataset.seatName).sort()")
            owners = seats.evaluate_all("(buttons) => [...new Set(buttons.map(b => b.closest('[data-instance]')?.dataset.instance))]")
            record("seats", bool(expected) and labels == expected and owners == ["local:" + project] and
                   any(slot["role"] == "lead" and slot.get("project") == project for slot in roster["slots"]))
            for width in (390, 1280):
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_function("width => innerWidth === width", arg=width)
                record("width-" + str(width), page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
            work = page.get_by_role("navigation", name="Project views").get_by_role("link", name="Work", exact=True)
            navigated = work.count() == 1
            if navigated:
                work.click()
                if not is_project(page.url):
                    raise AuditUnavailable("wrong_project")
                page.locator("#task-queue").wait_for()
                page.go_back(wait_until="domcontentloaded")
                graph.wait_for()
            record("return", navigated and is_project(page.url) and graph.is_visible() and
                   page.locator("#task-queue").count() == 0)
            if fetch("/api/health").get("release_ref") != revision:
                raise AuditUnavailable("release_changed")
            return revision, checks


if __name__ == "__main__":
    base, name, directory = sys.argv[1:]
    try:
        ref, checks = review(base.rstrip("/"), name, Path(directory))
        body = {"revision": ref, "checks": checks, "state": "checked"}
    except BrowserTimeout:
        body = {"state": "unavailable", "error": "timeout"}
    except AuditUnavailable as error:
        body = {"state": "unavailable", "error": str(error)}
    except Exception:
        # Driver exceptions can contain network values or browser output.
        body = {"state": "unavailable", "error": "browser_unavailable"}
    print(json.dumps({**body, "project": name, "checked_at": datetime.now(timezone.utc).isoformat()}))  # noqa: UP017
