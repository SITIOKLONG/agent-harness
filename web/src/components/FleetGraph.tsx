import { useRef, useState, type CSSProperties } from "react";
import type { AgentSlot, Ev } from "../types";
import { eventKey, formatClock, isFleetHandoff, mergeFleetEvents, runUrl, short, type FleetInstance } from "./fleetData";

const DESKS = [
  { label: "Lead", short: "Lead", tone: "gold" },
  { label: "Strategy", short: "Strategy", tone: "violet" },
  { label: "Builders", short: "Build", tone: "blue" },
  { label: "Checker", short: "Check", tone: "green" },
  { label: "Red team", short: "Review", tone: "rust" },
  { label: "Publishing", short: "Publish", tone: "green" },
  { label: "Writing", short: "Write", tone: "slate" },
  { label: "Hub", short: "Hub", tone: "slate" },
] as const;

// Design coordinates are relative to the canvas, not event arrival order.
const anchor = [
  [140, 105], [680, 103], [390, 105], [270, 300], [746, 303], [500, 460], [760, 460], [120, 460],
] as const;
const linkColors = ["#efbb71", "#9dd2ff", "#66e3f2", "#8de9ca", "#f08084", "#dfc584", "#a8bfd3", "#94abb7"] as const;
const sx = (x: number) => `${x / 9.5}%`;
const sy = (y: number) => `${y / 5.4}%`;

function pathFor(from: number, to: number, index: number) {
  let [x1, y1] = anchor[from] as readonly [number, number];
  let [x2, y2] = anchor[to] as readonly [number, number];
  if (from === to) {
    x1 -= 28; y1 += 19; x2 += 28; y2 += 19;
  }
  const sameBand = Math.abs(y1 - y2) < 32;
  // Leave distinct room for the three live route labels between adjacent desks.
  const offset = from === to ? 55 + index * 6 : sameBand
    ? (index % 2 === 0 ? 1 : -1) * (index % 2 === 0 ? 54 : 38) + (index === 2 ? 49 : 0)
    : (index % 2 === 0 ? 1 : -1) * (20 + Math.floor(index / 2) * 9);
  const x = (x1 + x2) / 2;
  const center = (y1 + y2) / 2;
  const label = Math.max(27, Math.min(515, center + offset));
  const y = label * 2 - center;
  return { d: `M ${x1} ${y1} Q ${x} ${y} ${x2} ${y2}`, left: sx(x), top: sy(label) };
}

function lane(value: string) {
  if (/^lead/i.test(value)) return 0;
  if (/^strateg/i.test(value)) return 1;
  if (/^build/i.test(value)) return 2;
  if (/^(verif|check)/i.test(value)) return 3;
  if (/^(red.team|review)/i.test(value)) return 4;
  if (/^publish/i.test(value)) return 5;
  if (/^writ/i.test(value)) return 6;
  return 7;
}

function name(agent: string) {
  const known = agent
    .replace(/^lead:dispatch$/, "Lead")
    .replace(/^strategize$/, "Strategy")
    .replace(/^verify:/, "Checker · ")
    .replace(/^red_team(?=#|$)/, "Red team")
    .replace(/^integrate:/, "Integrate · ");
  return known;
}

type Route = { key: string; from: string; to: string; events: Ev[]; old: boolean; instance: FleetInstance };
const direction = ({ from, to }: Route) => `${from} → ${to}`;
const instanceLabel = (instance: FleetInstance) => instance.label ||
  (/^[0-9a-f]{24,}$/i.test(instance.instance_id) ? `Instance ${instance.instance_id.slice(0, 8)}` : instance.instance_id);

function renderInstance(instance: FleetInstance, history: boolean) {
  const active = instance.status === "online" ? instance.active_runs ?? [] : [];
  const ids = new Set(active.map(({ id }) => id));
  const events = instance.status === "online" ? mergeFleetEvents(instance.handoffs ?? []).filter(isFleetHandoff) : [];
  const current = events.filter((event) => ids.has(event.run_id));
  const past = history ? events.filter((event) => !ids.has(event.run_id)) : [];
  const groups = new Map<string, Route>();
  for (const ev of [...current, ...past]) {
    const from = String(ev.data.from_agent);
    const to = String(ev.data.to_agent);
    const old = !ids.has(ev.run_id);
    // Instance namespace belongs to the trusted registry response, not the event payload.
    const key = JSON.stringify([instance.instance_id, old, from, to]);
    const route = groups.get(key) ?? { key, from, to, events: [], old, instance };
    route.events.push(ev);
    groups.set(key, route);
  }
  const routes = [...groups.values()];
  const recent = routes.filter(({ old }) => !old).slice(0, 3);
  const archived = routes.filter(({ old }) => old).slice(0, 12);
  const working = (instance.slots ?? []).filter((slot) =>
    instance.status === "online" && slot.status === "working" && slot.run_id && ids.has(slot.run_id));
  const traffic = DESKS.map((_, index) =>
    current.filter(({ data }) => lane(String(data.from_agent)) === index || lane(String(data.to_agent)) === index));
  const activity = DESKS.map((_, index) => mergeFleetEvents((instance.activity ?? []).filter((ev) =>
    ev.kind !== "handoff" && ids.has(ev.run_id) && lane(ev.node || ev.role) === index)));
  return { instance, active, ids, current, working, traffic, activity, routes: [...recent, ...archived] };
}

export function FleetGraph({ instances, status, sharedIdle = [] }: {
  instances: FleetInstance[]; status?: string; sharedIdle?: AgentSlot[];
}) {
  const canvas = useRef<HTMLDivElement>(null);
  const [history, setHistory] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const views = instances.map((instance) => renderInstance(instance, history));
  const focus = views.flatMap(({ routes }) => routes).find(({ key }) => key === selected);
  const idle = new Map<string, number>();
  for (const slot of sharedIdle) if (slot.status === "resting") {
    const label = DESKS[lane(slot.role)].label;
    idle.set(label, (idle.get(label) ?? 0) + 1);
  }
  for (const view of views) if (!view.instance.local && view.instance.status === "online") {
    for (const slot of view.instance.slots ?? []) if (slot.status === "resting") {
      const label = `${instanceLabel(view.instance)} · ${DESKS[lane(slot.role)].label}`;
      idle.set(label, (idle.get(label) ?? 0) + 1);
    }
  }

  return (
    <section className="fleet-topology" aria-labelledby="fleet-topology-title">
      <div className="fleet-bar">
        <div><div className="fleet-kicker">Coordination map</div><h2 id="fleet-topology-title">Fleet topology</h2></div>
        <button type="button" className="fleet-history" aria-pressed={history} disabled={!views.length}
          onClick={() => { setHistory(!history); setSelected(null); }}>History</button>
      </div>
      <div ref={canvas} className="fleet-live-canvas" role="group" aria-label="Fleet topology canvas">
        <button type="button" className="fleet-expand" title="Toggle full screen" aria-label="Toggle full screen"
          onClick={() => {
            const change = document.fullscreenElement ? document.exitFullscreen() : canvas.current?.requestFullscreen();
            void change?.catch(() => {});
          }}><svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6">
            <path d="M2.5 6V2.5H6m4 0h3.5V6m0 4v3.5H10M6 13.5H2.5V10" />
          </svg></button>
        {status && <p className="fleet-status" role="status">{status}</p>}
        {views.length > 0 && <div className="fleet-scroll" tabIndex={0}
          aria-label="Role desks, scroll across to see more">
          <div className="fleet-grid">
            {views.map(({ instance, active, working, traffic, activity, routes }) => (
              <article className="fleet-instance" key={instance.instance_id} data-instance={instance.instance_id}>
                <header className="fleet-instance-heading">
                  <a href={instance.dashboard_url} title={instance.instance_id}>{instanceLabel(instance)} <span aria-hidden="true">↗</span></a>
                  <span className="fleet-instance-state" data-online={instance.status === "online"}>
                    {instance.status === "offline" ? "Offline · retrying" :
                      active.length ? `${active.length} active run${active.length === 1 ? "" : "s"}` : "No active runs"}
                  </span>
                  {active.slice(0, 1).map((run) => <a className="fleet-current-order" href={runUrl(instance, run.id)} key={run.id}>
                    {short(run.goal, 140) || run.status.replace(/_/g, " ")}
                  </a>)}
                </header>
                {instance.status === "online" && (active.length > 0 || routes.length > 0) && <div className="fleet-scene">
                  <svg className="fleet-wires" viewBox="0 0 950 540" preserveAspectRatio="none" aria-hidden="true">
                    {routes.map((route, index) => {
                      const from = lane(route.from), to = lane(route.to);
                      const geometry = pathFor(from, to, index);
                      const marker = `fleet-arrow-${views.findIndex((item) => item.instance === instance)}-${index}`;
                      return <g key={route.key} style={{ color: linkColors[to] }} data-tone={route.old ? "old" : "recent"}>
                        <defs><marker id={marker} markerWidth="7" markerHeight="7" refX="5" refY="3"
                          orient="auto" markerUnits="userSpaceOnUse"><path d="M 0 0 L 6 3 L 0 6 z" fill="currentColor" /></marker></defs>
                        <path d={geometry.d} vectorEffect="non-scaling-stroke" markerEnd={`url(#${marker})`} />
                        {!route.old && index === 0 && <circle className="fleet-route-bead" r="2.5" fill="currentColor">
                          <animateMotion path={geometry.d} dur="4.5s" repeatCount="indefinite" />
                        </circle>}
                      </g>;
                    })}
                  </svg>
                  {DESKS.map((desk, i) => {
                    const seats = working.filter((slot) => lane(slot.node || slot.role) === i);
                    const report = activity[i][0];
                    const live = seats.length > 0 || traffic[i].length > 0 || !!report;
                    const [left, top] = anchor[i];
                    if (i === 3) {
                      const verdict = (instance.activity ?? []).find((event) => event.node === "publish" &&
                        event.kind === "status" && event.message === "publish done");
                      return <div key={desk.label} className="fleet-checker" style={{ left: sx(left), top: sy(top) }}>
                        <div className="fleet-checker-disc">VERIFY</div>
                        {verdict ? <a href={runUrl(instance, verdict.run_id)}>Accepted {verdict.run_id.slice(0, 8)} ↗</a> :
                          <span>{live ? "Independent verification" : "Verifier on standby"}</span>}
                      </div>;
                    }
                    return live ? (
                      <div className="fleet-desk" data-tone={desk.tone} key={desk.label} style={{ left: sx(left), top: sy(top) }}>
                        <div className="fleet-desk-kicker">{desk.label}</div>
                        <div className="fleet-seat">
                          <strong><span aria-hidden="true" />{seats[0] ? `${name(seats[0].name)}${seats.length > 1 ? ` +${seats.length - 1}` : ""}` : desk.label}</strong>
                          <small>{traffic[i].length ? `Coordinating ${traffic[i].length} message${traffic[i].length === 1 ? "" : "s"}` :
                            seats.length ? "Working now" : "Recent activity"}</small>
                          {report && <p>{short(report.message, 64)}</p>}
                        </div>
                      </div>
                    ) : null;
                  })}
                  {routes.map((route, index) => {
                    const from = lane(route.from), to = lane(route.to);
                    const geometry = pathFor(from, to, index);
                    const preview = !route.old && index === 0 ? short(route.events[0].message, 92) : "";
                    return <div key={route.key} className="fleet-track" style={{ left: geometry.left, top: geometry.top }}
                      data-tone={route.old ? "old" : "recent"}>
                      <button type="button" className="fleet-edge" data-left={anchor[from][0] > anchor[to][0]}
                        style={{ "--route-color": linkColors[to] } as CSSProperties}
                        aria-pressed={focus?.key === route.key}
                        aria-label={`${instanceLabel(instance)}, ${direction(route)}, ${route.events.length} messages`}
                        onClick={() => setSelected(focus?.key === route.key ? null : route.key)}>
                        <span className="fleet-badge">{direction(route)} · {route.events.length}</span>
                      </button>
                      {preview && <div className="fleet-wire-preview" aria-hidden="true">↳ {preview}</div>}
                    </div>;
                  })}
                  {!!instance.work_orders?.length && <div className="fleet-orders">
                    {instance.work_orders.filter(({ run_id }) => active.some(({ id }) => id === run_id)).slice(0, 4)
                      .map((order) => <a href={runUrl(instance, order.run_id)} key={JSON.stringify([order.run_id, order.id])}>
                        <span className="fleet-worker-ring" aria-hidden="true" />
                        {short(order.summary || order.id, 48)} · {order.status}
                      </a>)}
                  </div>}
                </div>}
                {active.length > 0 && !routes.length && <p className="fleet-empty">No recorded handoffs yet.</p>}
              </article>
            ))}
          </div>
        </div>}
        {focus && <section className="fleet-selection" aria-label="Selected handoff messages">
          <div className="fleet-selection-title">
            <div><span className="fleet-kicker">{instanceLabel(focus.instance)} · {focus.old ? "History" : "Current route"}</span>
              <strong>{direction(focus)}</strong></div>
            <button type="button" className="fleet-history" onClick={() => setSelected(null)}>Close messages</button>
          </div>
          <ul>
            {focus.events.map((ev) => <li key={eventKey(ev)}>
              <time dateTime={ev.ts}>{formatClock(ev.ts)}</time>
              <p>{ev.message || "(No message text)"}</p>
              <a href={`${runUrl(focus.instance, ev.run_id) ?? ""}#handoffs`}>Open run ↗</a>
            </li>)}
          </ul>
        </section>}
      </div>
      {idle.size > 0 && <details className="fleet-resting">
        <summary><strong>{[...idle.values()].reduce((a, b) => a + b, 0)} resting</strong>
          <span>Available seats, separate from active work</span></summary>
        <ul>{[...idle].map(([label, count]) => <li key={label}>{label} <span>{count} {count === 1 ? "seat" : "seats"}</span></li>)}</ul>
      </details>}
    </section>
  );
}
