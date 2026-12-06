import { useState, type CSSProperties } from "react";
import { aggregateHandoffs, isHandoff, preview, type HandoffEdge } from "../handoffs";
import type { FleetInstance } from "../types";

// Stable role lanes adapted from the 8422b77108b7 Fleet polish.
const lanes = ["Control", "Strategy", "Builders", "Verification", "Red team", "Publishing", "Writing"];

function lane(agent: string): number {
  if (/^strateg/.test(agent)) return 1;
  if (/^build/.test(agent)) return 2;
  if (/^verif/.test(agent)) return 3;
  if (/^(red_team|review)/.test(agent)) return 4;
  if (/^publish/.test(agent)) return 5;
  if (/^writ/.test(agent)) return 6;
  return 0;
}

function runUrl(instance: FleetInstance, runId: string) {
  return new URL(`r/${encodeURIComponent(runId)}`, instance.dashboard_url).href;
}

const direction = ({ from, to }: HandoffEdge) => `${from} → ${to}`;
const timestamp = (ts: string) => Date.parse(/[zZ]$|[+-]\d\d:\d\d$/.test(ts) ? ts : `${ts}Z`) || 0;
const shortMessage = (message: string) => preview(message.replace(/^\s*\x60\x60\x60[^\n]*$/gm, "").replace(/\x60/g, ""), 140);

function instanceView(instance: FleetInstance, history: boolean) {
  const active = instance.active_runs ?? [];
  const runIds = new Set(active.map(({ id }) => id));
  const events = (instance.handoffs ?? []).filter(isHandoff);
  const current = events.filter((event) => runIds.has(event.run_id));
  const past = history ? events.filter((event) => !runIds.has(event.run_id)) : [];
  const routes = [
    ...aggregateHandoffs(current).slice(0, 3).map((handoff) => ({ handoff, old: false })),
    ...aggregateHandoffs(past).map((handoff) => ({ handoff, old: true })),
  ].map((route) => ({
    ...route, instance, key: JSON.stringify([instance.instance_id, route.old, route.handoff.id]),
  }));
  return { instance, active, runIds, current, past, routes };
}

export function FleetGraph({ instances, status }: { instances: FleetInstance[]; status?: string }) {
  const [history, setHistory] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const views = instances.map((instance) => instanceView(instance, history));
  const routes = views.flatMap((view) => view.routes);
  const focus = routes.find((route) => route.key === selected);
  const latest = [...routes].filter(({ old }) => !old).sort((a, b) =>
    timestamp(b.handoff.latest.ts) - timestamp(a.handoff.latest.ts),
  )[0];

  return (
    <div className="fleet" role="group" aria-label="Fleet topology canvas">
      <div className="fleet-bar">
        <div>
          <strong>{instances.length} installations · {instances.filter(({ status }) => status === "online").length} online</strong>
          <span className="muted">Dedicated logical desks per installation · execution slots shared within each installation</span>
        </div>
        <button type="button" className="fleet-history" aria-pressed={history} disabled={!instances.length}
          onClick={() => { setHistory(!history); setSelected(null); }}>History</button>
      </div>
      {status && <p className="fleet-status muted" role="status">{status}</p>}
      {views.length > 0 && (
        <div className="fleet-scroll" tabIndex={0} aria-label="Fleet role lanes, scroll across to see more">
          <div className="fleet-grid">
            {views.map(({ instance, active, runIds, current, past, routes }) => (
              <div className="fleet-instance" key={instance.instance_id} data-instance={instance.instance_id}>
                <div className="fleet-instance-heading">
                  <a className="link" href={instance.dashboard_url}>{instance.instance_id} ↗</a>
                  <span className="muted">{instance.status === "offline" ? "Offline · retrying" :
                    instance.active_runs === undefined ? "Online · work orders unavailable" :
                    active.length ? `Online · ${active.length} active runs` : "Online · idle"}</span>
                  {instance.status === "online" &&
                    <span className="muted">{instance.activity?.length ?? 0} recent events · {current.length + past.length} handoffs in view</span>}
                  {active.length > 0 && <ul className="fleet-orders">
                    {active.map((run) => <li key={run.id}>
                      <a className="link" href={runUrl(instance, run.id)}>{run.id}</a>
                      {" · "}{run.status.replace(/_/g, " ")} · {preview(run.goal || "No goal", 85)}
                      {(instance.work_orders ?? []).filter(({ run_id }) => run_id === run.id).map((order) => (
                        <div className="muted" key={order.id}>
                          {preview(order.summary || order.id, 70)} · {order.status} · {order.owner || "unassigned"}
                        </div>
                      ))}
                    </li>)}
                  </ul>}
                </div>
                <div className="fleet-lanes">
                  {lanes.map((name, index) => {
                    const workers = (instance.slots ?? []).filter((slot) =>
                      slot.status === "working" && slot.run_id && runIds.has(slot.run_id) &&
                      lane(slot.node || slot.role) === index,
                    );
                    const messages = current.filter(({ data }) =>
                      lane(String(data.from_agent)) === index || lane(String(data.to_agent)) === index,
                    ).length;
                    const activity = (instance.activity ?? []).filter((event) =>
                      event.kind !== "handoff" && runIds.has(event.run_id) &&
                      lane(event.node || event.role) === index,
                    ).length;
                    const capacity = Object.entries(instance.capacities ?? {})
                      .filter(([role]) => lane(role) === index).reduce((total, [, n]) => total + n, 0);
                    return (
                      <div key={name} className="fleet-desk" data-idle={!workers.length && !messages && !activity}>
                        <strong>{name}</strong>
                        <span>{instance.status === "offline" ? "Unavailable" : `${activity} events · ${messages} handoffs`}</span>
                        {capacity > 0 && <span>{workers.length}/{capacity} shared slots working</span>}
                        {workers.length > 0 && <span>Owners · {workers.map(({ name }) => name).join(", ")}</span>}
                      </div>
                    );
                  })}
                </div>
                <div className="fleet-tracks">
                  {routes.map(({ handoff, key, old }) => {
                    const from = lane(handoff.from), to = lane(handoff.to);
                    return (
                      <div className="fleet-track" key={key} data-tone={old ? "old" : "recent"}>
                        <button type="button" className="fleet-edge" data-left={from > to} data-loop={from === to}
                          style={{ gridColumn: `${Math.min(from, to) + 1} / ${Math.max(from, to) + 2}`,
                            "--span": Math.abs(from - to) + 1 } as CSSProperties}
                          aria-pressed={focus?.key === key}
                          aria-label={`${instance.instance_id}, ${direction(handoff)}, ${handoff.count} messages${old ? ", history" : ""}`}
                          onClick={() => setSelected(focus?.key === key ? null : key)}>
                          <span className="fleet-wire" aria-hidden="true" />
                          <span className="fleet-badge">{direction(handoff)} · {handoff.count}</span>
                        </button>
                      </div>
                    );
                  })}
                  {!routes.length && <p className="fleet-empty muted">{instance.status === "offline" ?
                    "Waiting for the installation to reconnect." : "No handoffs in this view."}</p>}
                </div>
              </div>
            ))}
          </div>
        </div>
      )}
      {latest && <div className="fleet-preview">
        <div className="fleet-preview-heading">Latest active handoff · {latest.instance.instance_id}</div>
        <strong>{direction(latest.handoff)}</strong>
        <p>{shortMessage(latest.handoff.latest.message)}</p>
      </div>}
      {focus && <section className="fleet-preview" aria-label="Selected handoff messages">
        <div className="fleet-preview-heading">
          <span>{focus.old ? "Historical handoff" : "Selected handoff"} · {focus.instance.instance_id}</span>
          <button type="button" className="fleet-history" onClick={() => setSelected(null)}>Close messages</button>
        </div>
        <strong>{direction(focus.handoff)}</strong>
        <ul>
          {[...focus.handoff.messages].reverse().map((event) => <li key={JSON.stringify([event.run_id, event.id, event.ts])}>
            <a href={`${runUrl(focus.instance, event.run_id)}#handoffs`}>Run {event.run_id} ↗</a>
            <p>{event.message || "(no message text)"}</p>
          </li>)}
        </ul>
      </section>}
    </div>
  );
}
