// Run from web: node --test src/tests/topology-stream.test.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import ts from "typescript";

function load(file, imports) {
  const source = readFileSync(new URL(`../${file}`, import.meta.url), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  new Function("exports", "require", outputText)(exports, (name) => imports[name] ?? {});
  return exports;
}

function find(node, predicate) {
  if (Array.isArray(node)) {
    for (const child of node) {
      const result = find(child, predicate);
      if (result) return result;
    }
  } else if (node?.props) {
    if (predicate(node)) return node;
    return find(node.props.children, predicate);
  }
}

test("project topology reports SSE lifecycle without dropping handoffs", (t) => {
  const streams = [];
  const previous = globalThis.EventSource;
  t.after(() => {
    if (previous) globalThis.EventSource = previous;
    else delete globalThis.EventSource;
  });
  globalThis.EventSource = class extends EventTarget {
    constructor() { super(); streams.push(this); }
    close() { this.closed = true; }
    emit(type) { this.dispatchEvent(new Event(type)); }
  };

  // A minimal hook host lets the real stream effect and component render run
  // synchronously without adding a browser or renderer dependency.
  let host, project = "alpha";
  const jsx = (type, props, key) => ({ type, props, key });
  const runtime = { jsx, jsxs: jsx };
  const react = {
    useMemo: (fn) => fn(),
    useRef: (value) => {
      const index = host.index++;
      return host.values[index] ??= { current: value };
    },
    useState: (initial) => {
      const owner = host, index = owner.index++;
      if (!(index in owner.values)) owner.values[index] = initial;
      return [owner.values[index], (value) => {
        owner.values[index] = typeof value === "function" ? value(owner.values[index]) : value;
      }];
    },
    useEffect: (setup) => { host.setup ??= setup; },
  };
  const alphaEvents = [{ id: 1, kind: "handoff", run_id: "alpha-run", message: "alpha evidence",
    ts: "2026-01-01", data: { from_agent: "build#0.0", to_agent: "verify:smoke" } }];
  const imports = {
    react, "react/jsx-runtime": runtime,
    "react-router-dom": { useParams: () => ({ name: project }), useNavigate: () => {} },
    "@tanstack/react-query": {
      useQueryClient: () => ({ invalidateQueries: () => {} }),
      useQuery: ({ queryKey: [kind, name] }) => ({
        data: kind === "project-handoffs" ? { project: name, events: name === "alpha" ? alphaEvents : [] } : undefined,
      }),
      useMutation: () => ({}),
    },
    "../api": { api: {} },
    "@xyflow/react": { Position: { Left: 0, Right: 1 }, MarkerType: { ArrowClosed: 0 } },
  };
  imports["../hooks"] = load("hooks.ts", imports);
  imports["../handoffs"] = load("handoffs.ts", imports);
  const { HandoffTopology } = load("components/HandoffTopology.tsx", imports);
  imports["./HandoffTopology"] = { HandoffTopology };
  const { ProjectSwarm } = load("components/ProjectSwarm.tsx", imports);
  imports["../components/ProjectSwarm"] = { ProjectSwarm };
  const Project = load("pages/Project.tsx", imports).default;

  let key, scopedHost;
  function render() {
    host = { values: [], index: 0 };
    const swarm = find(Project(), (node) => node.type === ProjectSwarm);
    if (!scopedHost || swarm.key !== key) {
      scopedHost?.cleanup?.();
      scopedHost = { values: [], index: 0 };
      key = swarm.key;
    }
    host = scopedHost;
    host.index = 0;
    const view = ProjectSwarm(swarm.props);
    if (!host.cleanup) host.cleanup = host.setup();
    const graph = HandoffTopology(find(view, (node) => node.type === HandoffTopology).props);
    return {
      status: find(graph, (node) => node.props.role === "status" && node.props.className?.startsWith("live"))?.props.children,
      edge: find(graph, (node) => node.props.className === "handoff-edge"),
      messageStatus: find(view, (node) => node.props.className?.startsWith("live"))?.props.children,
    };
  }

  const initial = render();
  const [alpha] = streams;
  alpha.emit("open");
  const opened = render();
  assert.equal(opened.messageStatus, "alpha streaming");
  alpha.emit("error");
  const interrupted = render();
  assert.equal(interrupted.messageStatus, "offline");
  assert.equal(interrupted.status, "Reconnecting", "SSE error reached the project but not its topology");
  assert.equal(initial.status, "Connecting");
  assert.equal(opened.status, "Connected");
  assert.deepEqual(interrupted.edge, opened.edge);
  assert.equal(interrupted.edge.props.to, "/r/alpha-run#handoffs");
  alpha.emit("open");
  assert.equal(render().status, "Connected");
  project = "beta";
  assert.equal(render().status, "Connecting");
  assert.equal(render().edge, undefined);
  assert.equal(alpha.closed, true);
  alpha.emit("open");
  alpha.emit("hello");
  assert.equal(render().status, "Connecting");
  streams[1].emit("hello");
  assert.equal(render().status, "Connected");
});

test("run lifecycle SSE refreshes only the open lineage and preserves the selected row", async (t) => {
  const previous = globalThis.EventSource;
  t.after(() => {
    if (previous) globalThis.EventSource = previous;
    else delete globalThis.EventSource;
  });
  let stream;
  globalThis.EventSource = class extends EventTarget {
    constructor() { super(); stream = this; }
    close() {}
    emit(payload) { this.dispatchEvent(new MessageEvent("event", { data: JSON.stringify(payload) })); }
  };

  const jsx = (type, props) => ({ type, props });
  let host;
  const react = {
    useMemo: (fn) => fn(),
    useRef: (value) => host.values[host.index++] ??= { current: value },
    useState: (initial) => {
      const owner = host, index = owner.index++;
      if (!(index in owner.values)) owner.values[index] = initial;
      return [owner.values[index], (next) => {
        owner.values[index] = typeof next === "function" ? next(owner.values[index]) : next;
      }];
    },
    useEffect: (fn) => { host.effects.push(fn); },
  };
  const run = (id, status) => ({ id, project: "alpha", status, parent_id: null, cost: {} });
  const selectedRun = run("alpha-running", "running");
  let persisted = [run("alpha-other", "merged"), selectedRun];
  let lineage = persisted;
  let fetchLineage;
  const fetched = [];
  const invalidated = [];
  const pending = [];
  const imports = {
    react,
    "react/jsx-runtime": { jsx, jsxs: jsx },
    "react-router-dom": { useParams: () => ({ name: "alpha" }) },
    "../api": { api: { lineage: async (project) => { fetched.push(project); return persisted; } } },
    "@tanstack/react-query": {
      useQuery: ({ queryKey, queryFn }) => {
        if (queryKey[0] !== "runs") return {};
        fetchLineage = queryFn;
        return { data: lineage };
      },
      useQueryClient: () => ({
        invalidateQueries: ({ queryKey, exact }) => {
          invalidated.push({ queryKey, exact });
          if (queryKey[0] === "runs") pending.push(fetchLineage().then((data) => { lineage = data; }));
        },
      }),
      useMutation: () => ({}),
    },
  };
  imports["../hooks"] = load("hooks.ts", imports);
  const { Pill } = load("components/Pill.tsx", imports);
  imports["./Pill"] = { Pill };
  const { RunTree } = load("components/RunTree.tsx", imports);
  const { ProjectSwarm } = load("components/ProjectSwarm.tsx", imports);
  imports["../components/RunTree"] = { RunTree };
  imports["../components/ProjectSwarm"] = { ProjectSwarm };
  const Project = load("pages/Project.tsx", imports).default;

  const projectHost = { values: [] }, swarmHost = { values: [] };
  function render(Component, owner, props) {
    host = owner;
    host.index = 0;
    host.effects = [];
    return Component(props);
  }
  const projectView = () => render(Project, projectHost);
  const tree = () => RunTree(find(projectView(), (node) => node.type === RunTree).props);
  const row = () => find(tree(), (node) =>
    node.type === "button" && find(node, (child) => child.props.children === selectedRun.id));
  const paint = () => {
    const node = row();
    return { status: Pill(find(node, (child) => child.type === Pill).props).props,
      selected: node.props["aria-current"] };
  };

  row().props.onClick();
  const swarm = find(projectView(), (node) => node.type === ProjectSwarm);
  render(ProjectSwarm, swarmHost, swarm.props);
  const close = swarmHost.effects[0]();
  t.after(close);
  const running = { status: { className: "pill running", children: "running" }, selected: "true" };
  assert.deepEqual(paint(), running);

  const completion = { kind: "status", role: "orchestrator", node: "", data: {},
    message: "run finished: merged" };
  persisted = [persisted[0], { ...selectedRun, status: "merged" }];
  stream.emit({ ...completion, run_id: "beta-run" });
  assert.deepEqual(invalidated, []);
  assert.deepEqual(paint(), running);
  stream.emit({ ...completion, run_id: selectedRun.id });
  await Promise.all(pending);
  assert.deepEqual(fetched, ["alpha"]);
  assert.deepEqual(invalidated.filter(({ queryKey }) => queryKey[0] === "runs"),
    [{ queryKey: ["runs", "alpha"], exact: true }]);
  assert.deepEqual(paint(), {
    status: { className: "pill merged", children: "merged" }, selected: "true",
  });
});
