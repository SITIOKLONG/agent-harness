"""Compare project feeds over HTTP/1.1 on a local socket pair (Node 22+)."""
import os
import socket
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PARENT = "5ebbb8047fde45d5bc2d945f907ab8441f54b11a"

PROBE = """
import assert from "node:assert/strict";
import {Agent, createServer, get} from "node:http";
import {Socket} from "node:net";

const [parentPath, candidatePath, clientFd, serverFd] = process.argv.slice(1);
const parent = (await import(parentPath)).api;
const candidate = (await import(candidatePath)).api;
const run = (id, status, updated_at, project = "alpha") => ({id, status, updated_at, project});
const active = ["running", "queued", "waiting_approval"].map(
  status => run(status, status, "2020-01-01T00:00:00"));
active.push(run("older-running", "running", "2019-01-01T00:00:00"));
const retired = Array.from({length: 30}, (_, i) =>
  run("retired-" + i, "completed", "2023-01-01T00:00:00"));
const terminal = [
  run("tie-z", "failed", "2024-03-10T03:00:00.000001"),
  run("before", "completed", "2024-03-10T02:59:00"),
  run("latest", "completed", "2024-03-10T04:00:00Z"),
  run("second", "completed", "2024-03-10T04:30:00+01:00"),
  run("tie-a", "completed", "2024-03-10T03:00:00.000001"),
  run("same-millisecond", "completed", "2024-03-10T03:00:00"),
];
const foreign = [
  run("foreign-active", "running", "2020-01-01T00:00:00", "beta"),
  run("foreign-terminal", "completed", "2025-01-01T00:00:00", "beta"),
];
const owned = [...retired, ...terminal, ...active];
const all = [...foreign, ...owned];
const expected = [
  "running", "queued", "waiting_approval", "older-running", "latest", "second", "tie-a",
];
const history = new Map(all.map(({id}, i) => [id, [1, 2, 3].map(n => ({
  id: i * 3 + n, run_id: id, kind: "handoff", data: {from_agent: "builder", to_agent: "review"},
}))]));
const corrupt = {...history.get("foreign-active")[0], id: 1000};
const sameIds = (actual, wanted) => assert.deepEqual([...actual].sort(), [...wanted].sort());
let requests = [];
function route(path) {
  const url = new URL(path, "http://feed-fixture.test");
  const lineage = /^\\/api\\/projects\\/(alpha|beta)\\/lineage$/.exec(url.pathname);
  if (lineage) {
    requests.push(["lineage", lineage[1]]);
    return lineage[1] === "alpha" ? all : foreign;
  }
  const handoffs = /^\\/api\\/runs\\/([^/]+)\\/handoffs$/.exec(url.pathname);
  const id = handoffs?.[1] ?? url.searchParams.get("run_id");
  assert(history.has(id), path);
  assert(handoffs || url.pathname === "/api/events", path);
  requests.push([handoffs ? "handoffs" : "events", id, url.searchParams.get("limit")]);
  return id === "running" ? [...history.get(id), corrupt] : history.get(id);
}

// Both ends use Node's HTTP parser over connected kernel sockets, without a listener.
// Open the inherited Unix stream explicitly rather than probing its descriptor type.
const {Pipe, constants} = process.binding("pipe_wrap");
function connectedSocket(fd) {
  const handle = new Pipe(constants.SOCKET);
  assert.equal(handle.open(Number(fd)), 0);
  return new Socket({handle, readable: true, writable: true});
}
const client = connectedSocket(clientFd);
const incoming = connectedSocket(serverFd);
const server = createServer((req, res) => {
  assert.equal(req.method, "GET");
  res.setHeader("content-type", "application/json");
  res.end(JSON.stringify(route(req.url)));
});
server.emit("connection", incoming);
const agent = new Agent({keepAlive: true, maxSockets: 1});
agent.createConnection = () => client;
globalThis.fetch = path => new Promise((resolve, reject) => {
  get({host: "fixture", path, agent}, res => {
    const chunks = [];
    res.on("data", chunk => chunks.push(chunk));
    res.on("error", reject);
    res.on("end", () => resolve(new Response(Buffer.concat(chunks), {
      status: res.statusCode, headers: res.headers,
    })));
  }).on("error", reject);
});

const failures = [];
for (const [name, api] of [["parent", parent], ["candidate", candidate]]) {
  for (const [method, endpoint] of [["projectHandoffs", "handoffs"], ["projectEvents", "events"]]) {
    requests = [];
    const rows = await api[method]("alpha");
    const discoveries = requests.filter(([type]) => type === "lineage");
    const perRun = requests.filter(([type]) => type === endpoint);
    console.log(process.env.TZ, name, method,
      "total=" + requests.length, "discovery=" + discoveries.length,
      "per-run=" + perRun.length, "ids=" + perRun.map(([, id]) => id).join(","));
    try {
      assert.deepEqual(discoveries, [["lineage", "alpha"]]);
      assert.equal(requests.length, discoveries.length + perRun.length);
      assert.deepEqual(perRun.map(([, id]) => id), name === "parent" ? all.map(r => r.id) : expected);
      if (endpoint === "events") assert(perRun.every(([, , limit]) => limit === "120"));
      if (name === "candidate") {
        sameIds(rows.map(row => row.id), expected.flatMap(id => history.get(id).map(row => row.id)));
        assert(!rows.some(row => row.id === corrupt.id));
      }
    } catch (error) {
      failures.push(name + " " + method + ": " + error.stack);
    }
  }
}
assert.equal(failures.join("\\n"), "");
for (const api of [parent, candidate]) {
  for (const run of retired) {
    assert.deepEqual(await api.handoffs(run.id), history.get(run.id));
    assert.deepEqual(await api.events(run.id), history.get(run.id));
  }
  requests = [];
  const [alpha, beta] = await api.allProjectHandoffs(["alpha", "beta"]);
  assert.equal(requests.length, 2 + all.length + foreign.length);
  assert.equal(alpha.project, "alpha");
  assert.equal(beta.project, "beta");
  assert.deepEqual(alpha.events, owned.flatMap(run => history.get(run.id)));
  assert.deepEqual(beta.events, foreign.flatMap(run => history.get(run.id)));
  assert.deepEqual(alpha.mismatches, [
    ...foreign.flatMap(run => history.get(run.id).map(row => ({
      eventId: row.id, expectedRun: run.id, eventRun: run.id, lineageProject: "beta",
    }))),
    {eventId: corrupt.id, expectedRun: "running", eventRun: corrupt.run_id, lineageProject: "alpha"},
  ]);
  assert.deepEqual(beta.mismatches, []);
}
agent.destroy();
incoming.destroy();
"""


@pytest.mark.parametrize("timezone", ["UTC", "America/New_York"])
def test_project_feed(timezone, tmp_path):
    candidate = ROOT / "web/src/api.ts"
    blob = subprocess.check_output(["git", "hash-object", str(candidate)], cwd=ROOT,
                                   timeout=10, text=True).strip()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT,
                                   timeout=10, text=True).strip()
    print(f"parent={PARENT} candidate_head={head} candidate_api_blob={blob}")
    for file in ("api.ts", "handoffs.ts"):
        (tmp_path / file).write_bytes(subprocess.check_output(
            ["git", "show", f"{PARENT}:web/src/{file}"], cwd=ROOT, timeout=10,
        ))
    assert (tmp_path / "handoffs.ts").read_bytes() == candidate.with_name("handoffs.ts").read_bytes()
    client, server = socket.socketpair()
    with client, server:
        fds = (client.fileno(), server.fileno())
        result = subprocess.run(
            ["node", "--experimental-strip-types", "--input-type=module", "-e", PROBE,
             (tmp_path / "api.ts").as_uri(), candidate.as_uri(), *map(str, fds)],
            cwd=ROOT, env={**os.environ, "TZ": timezone}, pass_fds=fds,
            text=True, capture_output=True, timeout=15,
        )
    print(result.stdout, end="")
    assert result.returncode == 0, result.stderr
