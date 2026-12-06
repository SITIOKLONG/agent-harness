"""Opt-in release acceptance. See RELEASE_CANDIDATE.md for setup and scope."""
import asyncio
import base64
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import httpx
import pytest
from dotenv import dotenv_values

from swarm.install import bootstrap
from swarm.test_project_install import git, new_repo, ports, stop

ROOT = Path(__file__).resolve().parents[1]
RUN = "fleetaccept1"
SERVICE = """
import asyncio, sys
from pathlib import Path
from types import SimpleNamespace
from swarm import desk, graph, task_queue
from swarm.schemas import CooperativePlan
from swarm.config import settings

project = Path.cwd().parent
# Substitute provider responses only. Supply, leases, Git, verifier, and
# handoff recording run normally. Force a run ID collision across databases.
task_queue.uuid = SimpleNamespace(uuid4=lambda: SimpleNamespace(hex='fleetaccept1'))
if project.name == 'beta':
    desk.LEASE_SECONDS = 8

async def plan(*args, **kwargs):
    return CooperativePlan(items=[
        dict(id=name, summary=f'{project.name} {name}', scope=[name + '.txt'],
             depends_on=deps, acceptance='Write the project and item name')
        for name, deps in [('fast', []), ('slow', []), ('child', ['fast', 'slow'])]
    ])

async def build(manifest, wt, spec, *args, **kwargs):
    name = spec.focus_files[0]
    if name == 'slow.txt':
        while not (project / 'release-slow').exists():
            await asyncio.sleep(.05)
    if name == 'fast.txt':
        while not (project / 'release-fast').exists():
            await asyncio.sleep(.05)
    if name == 'child.txt':
        assert all((Path(wt.path) / f'{n}.txt').read_text() == f'{project.name} {n}'
                   for n in ('fast', 'slow'))
    (Path(wt.path) / name).write_text(spec.summary)
    return SimpleNamespace(summary=spec.summary)

graph.strategist.strategize = plan
graph.coding.build = build
from swarm.cli import main
sys.argv = ['swarm', 'serve']
raise SystemExit(main())
"""


def wait(fn, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if result := fn():
                return result
        except httpx.TransportError:
            pass
        time.sleep(.08)
    pytest.fail(f"timed out waiting for {fn.__name__}")


async def browser(ws_url, url, password, rows, state, evidence, working=None):
    import websockets

    async with websockets.connect(ws_url, max_size=16 * 1024 * 1024) as ws:
        request_id = 0

        async def call(method, **params):
            nonlocal request_id
            request_id += 1
            await ws.send(json.dumps(dict(id=request_id, method=method, params=params)))
            async with asyncio.timeout(15):
                while (message := json.loads(await ws.recv())).get("id") != request_id:
                    pass
            assert "error" not in message, message
            return message["result"]

        async def js(expression):
            result = await call("Runtime.evaluate", expression=expression, returnByValue=True)
            assert "exceptionDetails" not in result, result
            return result["result"].get("value")

        async def until(expression):
            async with asyncio.timeout(15):
                while not (value := await js(expression)):
                    await asyncio.sleep(.1)
            return value

        async def shot(name):
            await call("Page.bringToFront")
            png = await call("Page.captureScreenshot", format="png", optimizeForSpeed=True)
            (evidence / name).write_bytes(base64.b64decode(png["data"]))

        wires = "document.querySelectorAll('.fleet-wires g > path').length"
        detail = "document.querySelector('[aria-label=\"Selected handoff messages\"]')"

        auth = base64.b64encode(f"admin:{password}".encode()).decode()
        await call("Network.enable")
        await call("Network.setExtraHTTPHeaders", headers={"Authorization": "Basic " + auth})
        await call("Emulation.setDeviceMetricsOverride", width=1440, height=1180,
                   deviceScaleFactor=1, mobile=False)
        if working:
            await call("Page.navigate", url=url + "/p/project#fleet-topology")
            await until("""document.querySelectorAll('#fleet-topology button[data-seat-role="builder"][data-seat-state="working"]').length === 2""")
            assert await js("document.querySelectorAll('#fleet-topology [aria-label=\"Fleet topology canvas\"]').length") == 1
            assert await js("document.querySelectorAll('.fleet-live-canvas').length") == 1
            assert await js("""(() => {
              const map = document.querySelector('#fleet-topology .fleet-desk-map');
              const desk = name => map.querySelector(`[data-desk="${name}"]`).getBoundingClientRect();
              const lead=desk('lead'), build=desk('builder'), strategy=desk('strategist'), checker=desk('verifier');
              return lead.right < build.left && build.right < strategy.left && checker.top > lead.top
                && map.querySelector('.fleet-checker-disc').textContent.trim() === 'VERIFY'
                && map.querySelectorAll('.fleet-map-message').length === 1;
            })()""")
            await until("!!document.querySelector('#fleet-topology .fleet-map-message')")
            assert await js(wires) == 0
            assert await js("document.querySelectorAll('#fleet-topology .fleet-role-desk .fleet-edge').length === document.querySelectorAll('#fleet-topology .fleet-edge').length")
            assert await js("""[...document.querySelectorAll('#fleet-topology .fleet-route-messages p')].every(preview => {
              const box = preview.getBoundingClientRect(), desk = preview.closest('[data-desk]').getBoundingClientRect();
              return box.width > 0 && box.left >= desk.left && box.right <= desk.right + 1;
            })""")
            await shot("project-default-layout.png")

            await js("document.querySelector('#fleet-topology .fleet-map-message').click()")
            await until(f"!!{detail}")
            assert await js(f"{detail}.querySelector('li p').textContent") in {e["message"] for e in working}
            await until(f"{wires} === 1")
            await shot("project-one-handoff.png")
            await js(f"{detail}.querySelector('button').click()")
            assert await js(wires) == 0
            for event in working:
                endpoints = json.dumps([event["data"]["from_seat_id"], event["data"]["to_seat_id"]])
                route = f"""[...document.querySelectorAll('#fleet-topology .fleet-edge')].find(edge => {{
                    const [from, to] = {endpoints};
                    const a = JSON.parse(edge.dataset.fromSeat);
                    const b = JSON.parse(edge.dataset.toSeat);
                    return a[0] === 'seat' && b[0] === 'seat' && a[2] === from && b[2] === to;
                 }})"""
                await until(f"!!({route})")
                assert await js(f"({route}).getClientRects().length") == 1
                await js(f"({route}).click()")
                assert await js(f"{detail}.querySelector('p').textContent") == event["message"]
                assert (await js(f"{detail}.querySelector('a').href")).endswith(f"/r/{RUN}#handoffs")
                await until(f"{wires} === 1")
            seat = """document.querySelector('#fleet-topology button[data-seat-name="builder-2"]')"""
            await js(f"{seat}.click()")
            assert await js("""document.querySelector('[aria-label="Selected seat activity"] strong').textContent.includes('builder-2')""")
            await shot("project-individual-seats.png")
            await call("Emulation.setDeviceMetricsOverride", width=390, height=844,
                       deviceScaleFactor=1, mobile=False)
            assert await js("""(() => {
              const box = document.querySelector('#fleet-topology .fleet-scroll');
              box.scrollLeft = box.scrollWidth;
              const seats = [...box.querySelectorAll('button[data-seat-kind="seat"]')].map(x => x.getBoundingClientRect());
              return document.documentElement.scrollWidth === document.documentElement.clientWidth
                && box.scrollWidth > box.clientWidth && box.scrollLeft > 0
                && seats.every((a,i) => seats.slice(i+1).every(b =>
                  a.right <= b.left || b.right <= a.left || a.bottom <= b.top || b.bottom <= a.top));
            })()""")
            await shot("project-individual-seats-narrow.png")

            # Follow an actual message from the selected seat and use browser Back.
            await js("""document.querySelector('[aria-label="Selected seat activity"] .fleet-seat-traffic button').click()""")
            assert (await js(f"{detail}.querySelector('a').href")).endswith(f"/r/{RUN}#handoffs")
            await js(f"{detail}.querySelector('a').click()")
            await until(f"location.pathname === '/r/{RUN}' && location.hash === '#handoffs' && !!document.querySelector('#handoffs')")
            nav = await call("Page.getNavigationHistory")
            previous = nav["entries"][nav["currentIndex"] - 1]
            assert previous["url"].endswith("/p/project#fleet-topology")
            await call("Page.navigateToHistoryEntry", entryId=previous["id"])
            await until("location.hash === '#fleet-topology' && !!document.querySelector('#fleet-topology .fleet-desk-map')")
            assert await js("document.querySelectorAll('.fleet-live-canvas').length") == 1
            return

        await call("Page.navigate", url=url + "/fleet")
        await until("document.querySelectorAll('.fleet-instance .fleet-edge').length >= 6")
        assert await js("document.querySelectorAll('[aria-label=\"Fleet topology canvas\"]').length") == 1
        assert await js(wires) == 0
        assert await js("document.querySelectorAll('.fleet-map-message').length") == 2
        ids = await js("[...document.querySelectorAll('[data-instance]')].map(x => x.dataset.instance)")
        assert ids == [row["instance_id"] for row in rows]

        original_counts = {}
        for name, row in zip(("alpha", "beta"), rows, strict=True):
            # Both installs expose the same directed role names and run ID.
            selector = json.dumps(f'[data-instance="{row["instance_id"]}"]')
            event, = [e for e in row["handoffs"] if
                      e["data"]["from_agent"] == "verify:smoke#0.2" and
                      e["data"]["to_agent"] == "integrate:child"]
            edge = f"""[...document.querySelector({selector}).querySelectorAll('.fleet-edge')]
                .find(e => e.innerText.includes('verify:smoke#0.2 [stage] → integrate:child [stage]'))"""
            assert await js(f"({edge})?.querySelector('.fleet-route-direction').innerText") == "verify:smoke#0.2 [stage] → integrate:child [stage]"
            assert await js(f"({edge}).querySelector('.fleet-route-count').innerText") == "1"
            assert await js(f"({edge}).nextElementSibling.querySelector('p').innerText") == event["message"]
            assert await js(f"({edge}).closest('[data-desk]').dataset.desk") == "verifier"
            assert await js(f"({edge}).dataset.fromKind === 'stage' && ({edge}).dataset.toKind === 'stage'")
            # The default topology renders every body, including multiple messages on the same route.
            map_messages = await js(f"""[...document.querySelector({selector}).querySelectorAll('.fleet-route-messages > li')]
                .map(el => [JSON.parse(el.dataset.messageKey)[1], el.querySelector('p').textContent])""")
            assert sorted(map_messages) == sorted([e["id"], e["message"]] for e in row["handoffs"])
            actual = await js(f"""[...document.querySelector({selector}).querySelectorAll('[data-seat-kind="seat"]')]
                .map(el => el.dataset.seatName)""")
            assert sorted(actual) == sorted(slot["name"] for slot in row["slots"])
            original_counts[name] = await js(f"document.querySelector({selector}).querySelectorAll('.fleet-edge').length")
            assert await js(f"({edge}).getClientRects().length") == 1
            await js(f"({edge}).click()")
            assert await js(f"{detail}.querySelector('li p').textContent") == event["message"] == f"{name} child"
            assert await js(f"{detail}.querySelector('li a').href") == f'{row["dashboard_url"]}r/{RUN}#handoffs'
            assert await js(f"{detail}.querySelectorAll('li').length") == 1
            assert await js(wires) <= 1
        await shot("fleet-desktop.png")
        await call("Emulation.setDeviceMetricsOverride", width=390, height=844,
                   deviceScaleFactor=1, mobile=False)
        assert await js("""(() => {
          const box = document.querySelector('.fleet-scroll');
          box.scrollLeft = box.scrollWidth;
          // Desktop emulation can reserve a native vertical scrollbar inside 390px.
          return window.innerWidth === 390
            && document.documentElement.scrollWidth === document.documentElement.clientWidth
            && box.scrollWidth > box.clientWidth
            && box.scrollLeft > 0;
        })()""")
        await shot("fleet-narrow.png")

        state("stop_beta")
        await until(f"""document.querySelector('[data-instance="{ids[1]}"]')?.innerText
            .includes('Offline · retrying')""")
        assert await js(f"""document.querySelectorAll('[data-instance="{ids[1]}"] .fleet-edge').length""") == 0
        assert await js("!document.querySelector('[aria-label=\"Selected handoff messages\"]')")
        assert await js(f"""document.querySelectorAll('[data-instance="{ids[0]}"] .fleet-edge').length""") == original_counts["alpha"]
        state("approve_alpha")
        await until("document.querySelectorAll('.fleet-edge').length === 0")
        await js("document.querySelector('.fleet-bar button').click()")
        await until("document.querySelectorAll('.fleet-track[data-tone=old]').length > 3")
        assert await js(wires) == 0
        assert await js("document.querySelector('.fleet-map-message small').textContent.trim()") == "Last recorded handoff"
        state("restart_beta")
        await until(f"""document.querySelectorAll('[data-instance="{ids[1]}"] .fleet-edge').length >= {original_counts["beta"]}""")
        await call("Page.reload")
        await until(f"document.querySelectorAll('.fleet-edge').length >= {original_counts['beta']}")
        assert await js("document.querySelectorAll('.fleet-track[data-tone=old]').length") == 0
        assert await js(wires) == 0


def test_release_fleet(tmp_path):
    if not all(os.environ.get(key) for key in ("RC_CHROME", "RC_WEB_DIST")):
        pytest.skip("set RC_CHROME and RC_WEB_DIST to run the live Fleet acceptance")
    chrome = os.environ["RC_CHROME"]
    dist = Path(os.environ["RC_WEB_DIST"]).resolve(strict=True)
    registry = tmp_path / "fleet.json"
    projects = {}
    entries = []
    source = os.environ.get("RC_UPSTREAM", str(ROOT))
    # Get all three ports while both API reservations are held.
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        chrome_port = reserve.getsockname()[1]
        api_ports = ports()
    with ExitStack() as stack, httpx.Client(timeout=3, trust_env=False) as http:
        for name, port in zip(("alpha", "beta"), api_ports, strict=True):
            root = new_repo(tmp_path / name)
            checkout = bootstrap(root, source, port)
            assert git(checkout, "rev-parse", "HEAD") == git(ROOT, "rev-parse", "HEAD")
            (checkout / "web").mkdir(exist_ok=True)
            shutil.copytree(dist, checkout / "web/dist")
            profile = checkout / ".swarm-install/profiles/project/manifest.yaml"
            values = dotenv_values(checkout / ".env")
            tokens = {worker: secrets.token_urlsafe(32) for worker in ("old", "current")}
            values.update(AUTO_APPROVE="false", REPORT_ENABLED="false", BUILDER_SLOTS="2",
                          RUN_BUDGET_S="60", FLEET_REGISTRY=str(registry))
            if name == "beta":
                values["EXTERNAL_WORKER_TOKENS"] = json.dumps(tokens)
            (checkout / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
            check = (
                "import json, os; from pathlib import Path; "
                "tier=os.environ['SWARM_TIER']; "
                "stem=Path.cwd().name.rsplit('-', 2)[-2]; "
                f"names=[stem] if tier=='smoke' else {['fast', 'slow', 'child']!r}; "
                f"assert all(Path(n+'.txt').read_text()=={name!r}+' '+n for n in names); "
                "print(json.dumps(dict(passed=True, score=1)))"
            )
            profile.write_text(json.dumps(dict(
                json.loads(profile.read_text()), enabled=True, builder_mode="cooperative",
                external_workers=name == "beta", allow=["*.txt"],
                roles={"red_team": False, "writer": False},
                verify=dict.fromkeys(("smoke", "medium", "full"),
                                     shlex.join([sys.executable, "-c", check])),
            )))
            url = f"http://127.0.0.1:{port}"
            entries.append(dict(instance_id=values["INSTANCE_ID"], url=url,
                                token_env=f"RC_FLEET_{name.upper()}"))
            projects[name] = dict(root=root, checkout=checkout, url=url, values=values,
                                  tokens=tokens, log=stack.enter_context((tmp_path / f"{name}.log").open("w")))

        registry.write_text(json.dumps(entries))
        env = {**os.environ, **{e["token_env"]: p["values"]["FLEET_READ_TOKEN"]
                              for e, p in zip(entries, projects.values(), strict=True)}}

        def start(p):
            p["proc"] = subprocess.Popen([sys.executable, "-c", SERVICE], cwd=p["checkout"],
                                         env={**env, "PYTHONPATH": str(p["checkout"] / "src")},
                                         stdout=p["log"], stderr=p["log"])
            stack.callback(stop, p["proc"])
            wait(lambda: http.get(p["url"] + "/api/health").is_success)

        def api(p, path, **body):
            options = dict(auth=("admin", p["values"]["DASHBOARD_PASSWORD"]))
            url = p["url"] + "/api/" + path
            response = http.post(url, json=body, **options) if body else http.get(url, **options)
            return response.raise_for_status().json()

        def items(p):
            return {r["id"]: r for r in api(p, f"runs/{RUN}/work-items")}

        def active(p, *names):
            rows = items(p)
            return all(rows.get(name, {}).get("status") == "building" for name in names)

        def worker(item, path, who="current", **body):
            return http.post(beta["url"] + f"/api/external-workers/project/runs/{RUN}/items/{item}/{path}",
                             headers={"Authorization": f"Bearer {beta['tokens'][who]}"},
                             json=body or None)

        def submit(item, claim, who="current"):
            return worker(item, f"claims/{claim['generation']}/submit", who,
                          files={f"{item}.txt": f"beta {item}"})

        def approve(p):
            assert api(p, f"runs/{RUN}/approve", approved=True)["status"] == "merged"
            [record] = api(p, "projects/project/library?view=approved-bases")["entries"]
            assert record["run_id"] == RUN and record["validation"]["passed"] is True
            assert git(p["root"], "rev-list", "--count", "HEAD").strip() == b"1"
            assert git(p["root"], "rev-parse", f"swarm/{RUN}-integration").decode().strip() == record["revision"]

        alpha, beta = projects.values()
        for p in projects.values():
            start(p)
            api(p, "projects/project/queue", goal="Matching release display label")
        wait(lambda: active(alpha, "fast", "slow"))
        wait(lambda: len(items(beta)) == 3)
        browser_log = stack.enter_context((tmp_path / "chrome.log").open("w"))
        proc = subprocess.Popen(
            [chrome, "--headless", "--disable-dev-shm-usage",
             f"--user-data-dir={tmp_path / 'browser'}", f"--remote-debugging-port={chrome_port}",
             "about:blank"], stdout=browser_log, stderr=browser_log)
        stack.callback(stop, proc)
        targets = wait(lambda: http.get(f"http://127.0.0.1:{chrome_port}/json").json())
        page = next(t for t in targets if t["type"] == "page")

        def builder_routes():
            events = [e for e in api(alpha, f"runs/{RUN}/handoffs")
                      if e["data"].get("topic") == "work_item" and e["data"].get("to_slot") in {"builder-1", "builder-2"}]
            return events if len(events) == 2 and all(e["data"].get("from_slot") for e in events) else None

        working = wait(builder_routes)
        assert {event["data"]["to_slot"] for event in working} == {"builder-1", "builder-2"}
        asyncio.run(browser(page["webSocketDebuggerUrl"], alpha["url"],
                            alpha["values"]["DASHBOARD_PASSWORD"], [], None, tmp_path, working=working))
        assert items(alpha)["child"]["status"] == "pending"
        fast = worker("fast", "claim").raise_for_status().json()
        old = worker("slow", "claim", "old").raise_for_status().json()
        assert fast["instance_id"] == old["instance_id"] == entries[1]["instance_id"]
        assert active(alpha, "fast", "slow") and active(beta, "fast", "slow")
        assert worker("child", "claim").status_code == 409
        assert submit("fast", fast).status_code == 202
        (alpha["root"] / "release-fast").touch()
        wait(lambda: items(alpha)["fast"]["status"] == items(beta)["fast"]["status"] == "integrated")
        assert items(alpha)["child"]["status"] == "pending"
        assert worker("child", "claim").status_code == 409
        time.sleep(max(0, old["expires_at"] - time.time()) + .1)
        current = worker("slow", "claim").raise_for_status().json()
        assert current["generation"] == old["generation"] + 1
        assert submit("slow", old, "old").status_code == 409
        assert submit("slow", current).status_code == 202
        wait(lambda: items(beta)["slow"]["status"] == "integrated")
        child = worker("child", "claim").raise_for_status().json()
        assert set(child["dependencies"]) == {"fast", "slow"}
        assert submit("child", child).status_code == 202
        (alpha["root"] / "release-slow").touch()
        for p in projects.values():
            wait(lambda: api(p, f"runs/{RUN}")["run"]["status"] == "waiting_approval")
            rows = items(p)
            assert set(rows) == {"fast", "slow", "child"}
            assert all(r["status"] == "integrated" and r["commit"] for r in rows.values())
            assert not (p["checkout"] / f".swarm-install/runs/{RUN}/publish.json").exists()
            assert http.post(p["url"] + "/api/projects/project/queue", json={"goal": "forbidden"},
                             headers={"Authorization": f"Bearer {p['values']['FLEET_READ_TOKEN']}"}).status_code == 401

        registry_response = api(alpha, "fleet/registry")
        rows = registry_response["instances"]
        assert registry_response["configured"]
        serialized = json.dumps(registry_response)
        for p in projects.values():
            assert all(p["values"][key] not in serialized
                       for key in ("FLEET_READ_TOKEN", "DASHBOARD_PASSWORD"))
        assert rows[0]["instance_id"] != rows[1]["instance_id"]
        for (name, p), row in zip(projects.items(), rows, strict=True):
            assert row["status"] == "online"
            assert row["dashboard_url"] == p["url"] + "/"
            assert row["handoffs"]
            recorded = api(p, f"runs/{RUN}/handoffs")
            assert all(event in recorded for event in row["handoffs"])
            assert {e["data"]["item"] for e in row["activity"]
                    if e["kind"] == "metric" and e["data"].get("passed") and e["data"].get("item")} == {
                        "fast", "slow", "child"}
            assert all(other + " child" != e["message"] for other in projects if other != name
                       for e in row["handoffs"])
        (tmp_path / "fleet-active.json").write_text(json.dumps(rows, indent=2))

        # Use a fresh target for the registry tour. The first project has a live
        # EventSource and may keep a disconnected DevTools session attached.
        devtools = f"http://127.0.0.1:{chrome_port}"
        first_page = page
        page = http.put(devtools + "/json/new?about:blank").raise_for_status().json()
        http.get(devtools + f"/json/close/{first_page['id']}").raise_for_status()
        actions = {"stop_beta": lambda: stop(beta["proc"]), "approve_alpha": lambda: approve(alpha),
                   "restart_beta": lambda: start(beta)}
        asyncio.run(browser(page["webSocketDebuggerUrl"], alpha["url"],
                            alpha["values"]["DASHBOARD_PASSWORD"], rows,
                            lambda action: actions[action](), tmp_path))
        approve(beta)
        print(f"Fleet release evidence (active snapshot and screenshots): {tmp_path}")
