"""Read-only Chromium journey for the project dashboard, run by the host audit timer."""
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def review(origin, project, profile_dir):
    from urllib.parse import quote

    checks = []
    revision = ""
    def record(key, description, passed):
        checks.append({"key": key, "description": description, "passed": bool(passed)})

    credentials = {"username": os.environ["DASHBOARD_USER"], "password": os.environ["DASHBOARD_PASSWORD"],
                   "origin": origin}
    with sync_playwright() as engine, tempfile.TemporaryDirectory(dir=profile_dir) as profile:
        browser = engine.chromium.launch_persistent_context(
            profile, executable_path=os.environ.get("CHROMIUM_BIN", "/snap/bin/chromium"),
            http_credentials=credentials, viewport={"width": 1280, "height": 900},
            env={k: v for k, v in os.environ.items() if k not in ("DASHBOARD_USER", "DASHBOARD_PASSWORD")},
            args=["--disable-dev-shm-usage"], chromium_sandbox=True,
        )
        try:
            page = browser.new_page()
            page.set_default_timeout(7000)
            health = browser.request.get(origin + "/api/health").json()
            revision = health["release_ref"]
            page.goto(origin, wait_until="domcontentloaded")
            cards = page.locator(".portfolio-card")
            cards.first.wait_for()
            card = cards.filter(has=page.get_by_role("heading", name=project, exact=True))
            link = card.get_by_role("link", name="Open Fleet topology")
            record("discover", "Find this project's team directly from the project dashboard", link.count() == 1)
            if link.count() == 1:
                link.click()
            else:
                page.goto(origin + "/p/" + quote(project, safe=""), wait_until="domcontentloaded")
            graph = page.locator("#fleet-topology")
            graph.wait_for()
            seats = graph.locator("button[data-seat-role]")
            seats.first.wait_for()
            record("focus", "Open one topology without loading work, policy, deployment or run reports",
                   page.locator(".fleet-topology").count() == 1 and
                   page.locator("#task-queue, #deployment, #policy-evolution, .run-view").count() == 0)
            roster = browser.request.get(origin + "/api/projects/" + quote(project, safe="") + "/agents").json()
            expected = sorted(s["name"] for s in roster["slots"] if s.get("project") == project)
            labels = seats.evaluate_all("(buttons) => buttons.map(b => b.dataset.seatName).sort()")
            record("seats", "Match every named seat to the project's roster, including its Lead",
                   bool(expected) and sorted(labels) == expected and any(s["role"] == "lead" for s in roster["slots"]))
            for width in [390, 1280]:
                page.set_viewport_size({"width": width, "height": 900})
                page.wait_for_function("width => innerWidth === width", arg=width)
                record("width-" + str(width), f"Read the team page at {width}px without horizontal page scrolling",
                       page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"))
            work = page.get_by_role("navigation", name="Project views").get_by_role("link", name="Work", exact=True)
            if work.count() == 1:
                work.click()
                page.locator("#task-queue").wait_for()
                page.go_back(wait_until="domcontentloaded")
            record("return", "Open this team's work queue and return to its topology with browser Back",
                   work.count() == 1 and graph.is_visible() and page.locator("#task-queue").count() == 0)
            if browser.request.get(origin + "/api/health").json().get("release_ref") != revision:
                raise RuntimeError("Release changed")
            return revision, checks
        finally:
            browser.close()


if __name__ == "__main__":
    base, name, directory = sys.argv[1:]
    assert urlsplit(base).scheme in ("https", "http") and urlsplit(base).path in ("", "/")
    try:
        ref, checks = review(base.rstrip("/"), name, Path(directory))
        body = {"revision": ref, "checks": checks, "state": "checked"}
    except Exception as error:
        # A browser, transport, or locator failure cannot produce a passing review.
        body = {"state": "unavailable", "error": type(error).__name__}
    print(json.dumps({**body, "project": name, "checked_at": datetime.now(UTC).isoformat()}))
