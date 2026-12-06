import { mergeFleetEvents } from "./fleetData";
import { useEffect, useId, useRef, useState } from "react";
import type { AgentSlot } from "../types";
import { eventKey, formatClock, runUrl, short, type FleetInstance } from "./fleetData";
import { fleetSeats, type FleetSeat, type SeatGroup, type SeatHandoff } from "./fleetSeats";
import "./fleet.css";

const MIN_WIDTH = 680;
const PAD = 16;
const BOX_WIDTH = 166;
const BOX_HEIGHT = 76;
const CELL_WIDTH = 212;
const CELL_HEIGHT = 102;
const ROUTE_HEIGHT = 49;
const HEADER = 55;

const names: Record<string, string> = {
  lead: "Lead", strategist: "Strategist", builder: "Builder", verifier: "Verifier",
  red_team: "Red team", writer: "Writer", publisher: "Publisher",
};

const instanceLabel = ({ label, instance_id }: FleetInstance) => label ||
  (/^[0-9a-f]{24,}$/i.test(instance_id) ? `Instance ${instance_id.slice(0, 8)}` : instance_id);

function endpointLabel(seat: FleetSeat) {
  return seat.kind === "stage" ? `${seat.label} [stage]` : seat.label;
}

const direction = ({ from, to }: SeatHandoff) => `${endpointLabel(from)} → ${endpointLabel(to)}`;

type Point = { x: number; y: number; column: number };
type RoutePoint = SeatHandoff & { x: number; y: number; d: string; pointsLeft: boolean };
type GroupLayout = SeatGroup & { top: number; height: number; paths: RoutePoint[] };

function place(groups: SeatGroup[], width: number) {
  const columns = Math.max(3, Math.floor((width - 2 * PAD) / CELL_WIDTH));
  const stride = (width - PAD * 2) / columns;
  const positions = new Map<string, Point>();
  let top = 0;
  const slabs: GroupLayout[] = [];
  const lanes = new Map<string, number>();
  for (const group of groups) {
    for (const [index, seat] of group.seats.entries()) {
      const column = index % columns;
      positions.set(seat.id, { x: PAD + column * stride, y: top + HEADER + Math.floor(index / columns) * CELL_HEIGHT, column });
    }
    const rows = Math.ceil(group.seats.length / columns);
    const firstLane = top + HEADER + rows * CELL_HEIGHT + 7;
    const height = firstLane - top + (group.routes.length ? group.routes.length * ROUTE_HEIGHT + 5 : 4);
    lanes.set(group.key, firstLane);
    slabs.push({ ...group, top, height, paths: [] });
    top += height;
  }
  for (const group of slabs) {
    group.paths = group.routes.map((route, index) => {
      const from = positions.get(route.from.id)!;
      const to = positions.get(route.to.id)!;
      const y = lanes.get(group.key)! + index * ROUTE_HEIGHT;
      const sx = from.x + BOX_WIDTH;
      const sy = from.y + BOX_HEIGHT / 2;
      const tx = to.x + BOX_WIDTH;
      const ty = to.y + BOX_HEIGHT / 2;
      const sameColumn = from.column === to.column;
      const gutter = 9 + index % 8 * 2;
      const a = sx + gutter;
      const b = tx + gutter + 4;
      // Route columns sit outside all seat boxes. Parallel messages get their own labeled lanes.
      const loop = sx > width / 2 ? sx - 132 : sx + 132;
      const x = sameColumn ? loop : (a + b) / 2;
      const cross = sameColumn ? `V ${y} H ${loop} v 7 H ${b}` : `V ${y} H ${b}`;
      const d = `M ${sx} ${sy} H ${a} ${cross} V ${ty} H ${tx + 3}`;
      return { ...route, x: Math.min(width - 127, Math.max(127, x)), y, d, pointsLeft: from.x > to.x };
    });
  }
  return { slabs, positions, height: top };
}

function seatPhase(seat: FleetSeat) {
  const actual = seat.kind === "seat";
  const working = actual && seat.status === "working";
  return actual ? working ? "Working" : seat.status === "resting" ? "Available" : seat.status ?? "Status unknown"
    : seat.kind === "recorded" ? "Recorded seat · status unknown"
      : seat.kind === "stage" ? "Stage · seat not recorded" : "Endpoint not recorded";
}

function SeatBox({ seat, x, y, selected, onClick }: {
  seat: FleetSeat; x: number; y: number; selected: boolean; onClick: () => void;
}) {
  const actual = seat.kind === "seat";
  const working = actual && seat.status === "working";
  const phase = seatPhase(seat);
  return (
    <button type="button" className="fleet-agent-seat" data-seat-id={seat.id} data-seat-kind={seat.kind}
      data-seat-name={seat.label} data-seat-role={seat.role} data-seat-state={working ? "working" : seat.status ?? seat.kind}
      aria-label={`Show activity for ${endpointLabel(seat)}`} aria-pressed={selected} onClick={onClick}
      style={{ left: x, top: y, width: BOX_WIDTH, height: BOX_HEIGHT }}>
      <span className="fleet-seat-role">{actual ? names[seat.role ?? ""] ?? seat.role ?? "Agent" :
        seat.kind === "recorded" ? "Recorded assignment" : seat.kind === "stage" ? "Workflow stage" : "Unknown"}</span>
      <strong className="fleet-seat-name" title={seat.label}>{seat.label}</strong>
      <small title={seat.node || phase}>{phase}{working && seat.node && ` · ${seat.node}`}</small>
    </button>
  );
}

export function FleetGraph({ instances, status, sharedIdle = [], sharedSlots, title = "Fleet topology", sectionId, showOrder = true }: {
  instances: FleetInstance[]; status?: string; sharedIdle?: AgentSlot[]; sharedSlots?: AgentSlot[];
  title?: string; sectionId?: string; showOrder?: boolean;
}) {
  const canvas = useRef<HTMLDivElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const details = useRef<HTMLElement>(null);
  const uid = useId().replace(/[^a-z0-9]/gi, "");
  const [viewport, setViewport] = useState(MIN_WIDTH);
  const [includeHistory, setHistory] = useState<boolean | null>(null);
  const lastRun = sectionId === "fleet-topology" && instances.length === 1 && !instances[0].active_runs?.length
    ? mergeFleetEvents(instances[0].handoffs || [])[0]?.run_id : undefined;
  const history = includeHistory ?? !!lastRun;
  const displayed = includeHistory === null && lastRun ? instances.map(i => ({
    ...i, handoffs: i.handoffs?.filter(e => e.run_id === lastRun),
  })) : instances;
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedSeat, setSelectedSeat] = useState<string | null>(null);
  const width = Math.max(MIN_WIDTH, viewport);
  const groups = fleetSeats(displayed, sharedSlots ?? sharedIdle, history);
  const { slabs, positions, height } = place(groups, width);
  const routes = slabs.flatMap(({ paths }) => paths);
  const focus = routes.find(({ key }) => key === selected);
  const seatGroup = slabs.find(({ seats }) => seats.some(({ id }) => id === selectedSeat));
  const seat = seatGroup?.seats.find(({ id }) => id === selectedSeat);
  const seatRun = seat?.runId && seatGroup?.instance?.active_runs?.some(({ id }) => id === seat.runId)
    ? runUrl(seatGroup.instance, seat.runId) : undefined;
  const traffic = seat ? routes.filter(({ from, to }) => from.id === seat.id || to.id === seat.id) : [];
  const titleId = sectionId ? `${sectionId}-title` : `fleet-topology-title-${uid}`;
  const canvasTitle = title === "Fleet topology" ? "Fleet topology canvas" : `${title} canvas`;

  useEffect(() => {
    const node = scroll.current;
    if (!node) return;
    const observer = new ResizeObserver(([entry]) => setViewport(Math.floor(entry.contentRect.width)));
    observer.observe(node);
    return () => observer.disconnect();
  }, [groups.length > 0]);
  useEffect(() => {
    if (selected || selectedSeat) details.current?.scrollIntoView({ block: "nearest" });
  }, [selected, selectedSeat]);

  return (
    <section className="fleet-topology" id={sectionId} aria-labelledby={titleId}>
      <div className="fleet-bar">
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="fleet-history" aria-pressed={history}
          disabled={!instances.some(({ handoffs }) => handoffs?.length)}
          onClick={() => { setHistory(!history); setSelected(null); setSelectedSeat(null); }}>{lastRun && includeHistory === null ? "Latest run · history" : "History"}</button>
      </div>
      <div ref={canvas} className="fleet-live-canvas" role="group" aria-label={canvasTitle}>
        <button type="button" className="fleet-expand" title="Toggle full screen" aria-label="Toggle full screen"
          onClick={() => {
            const change = document.fullscreenElement ? document.exitFullscreen() : canvas.current?.requestFullscreen();
            void change?.catch(() => {});
          }}><svg width="15" height="15" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.6">
            <path d="M2.5 6V2.5H6m4 0h3.5V6m0 4v3.5H10m-4 0H2.5V10" /></svg></button>
        {status && <p className="fleet-status" role="status">{status}</p>}
        {groups.length > 0 && <div ref={scroll} className="fleet-scroll" tabIndex={0}
          aria-label="Scroll across to see individual seats">
          <div className="fleet-grid fleet-seat-grid" style={{ width, height }}>
            <svg className="fleet-seat-wires" width={width} height={height} aria-hidden="true">
              <defs>
                <marker id={`route-${uid}`} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
                  <path d="M0 0 L8 4 L0 8 Z" fill="#6fe5ef" />
                </marker>
              </defs>
              {routes.map(({ key, d, historical }) => (
                <g key={key} data-tone={historical ? "old" : "recent"}>
                  <path d={d} markerEnd={`url(#route-${uid})`} />
                </g>
              ))}
            </svg>
            {slabs.map((slab) => {
              const instance = slab.instance;
              const active = instance?.status === "online" ? instance.active_runs ?? [] : [];
              const capacity = Object.values(instance?.capacities ?? {}).reduce((total, count) => total + count, 0);
              const reported = slab.seats.filter(({ kind }) => kind === "seat").length;
              return (
                <article className="fleet-instance fleet-seat-group" key={slab.key}
                  data-instance={instance?.instance_id} data-group={slab.key} style={{ top: slab.top, height: slab.height }}>
                  <header className="fleet-instance-heading">
                    {instance ? <a href={instance.dashboard_url} title={instance.instance_id}>{instanceLabel(instance)} <span aria-hidden="true">↗</span></a>
                      : <strong>Shared execution pool</strong>}
                    <span className="fleet-instance-state" data-online={instance ? instance.status === "online" : undefined}>
                      {!instance ? "Not assigned to a project" : instance.status === "offline" ? "Offline · retrying"
                        : instance.status === "disabled" ? "Disabled"
                          : active.length ? `${active.length} active run${active.length === 1 ? "" : "s"}` : "No active runs"}
                    </span>
                    {showOrder && active.slice(0, 1).map((run) => <a className="fleet-current-order" href={instance && runUrl(instance, run.id)} key={run.id}>
                      {short(run.goal, 140) || run.status.replace(/_/g, " ")}
                    </a>)}
                    {capacity > reported && instance?.status === "online" && <span className="fleet-instance-state">
                      {reported} of {capacity} named seats reported
                    </span>}
                  </header>
                  {slab.seats.map((seat) => {
                    const { x, y } = positions.get(seat.id)!;
                    return <SeatBox key={seat.id} seat={seat} x={x} y={y - slab.top} selected={selectedSeat === seat.id}
                      onClick={() => { setSelected(null); setSelectedSeat(selectedSeat === seat.id ? null : seat.id); }} />;
                  })}
                  {slab.paths.map((route, index) => (
                    <div key={route.key} className="fleet-track fleet-seat-track" data-tone={route.historical ? "old" : "recent"}
                      style={{ top: route.y - slab.top, left: route.x }}>
                      <button type="button" className="fleet-edge" data-left={route.pointsLeft}
                        data-from-seat={route.from.id} data-to-seat={route.to.id}
                        data-from-kind={route.from.kind} data-to-kind={route.to.kind}
                        aria-pressed={focus?.key === route.key}
                        aria-label={`${instance ? instanceLabel(instance) : "Shared"}, ${direction(route)}, ${route.events.length} messages`}
                        onClick={() => { setSelectedSeat(null); setSelected(focus?.key === route.key ? null : route.key); }}>
                        <span className="fleet-badge">{direction(route)} · {route.events.length}</span>
                      </button>
                      {!route.historical && index < 3 && <div className="fleet-wire-preview" aria-hidden="true">↳ {short(route.events[0].message, 85)}</div>}
                    </div>
                  ))}
                </article>
              );
            })}
          </div>
        </div>}
        {seat && <section ref={details} className="fleet-selection" aria-label="Selected seat activity">
          <div className="fleet-selection-title">
            <div><span className="fleet-kicker">{seatGroup?.instance ? instanceLabel(seatGroup.instance) : "Shared execution pool"}</span>
              <strong>{endpointLabel(seat)} · {seatPhase(seat)}</strong>
              {seat.node && <p>{seat.node}</p>}
              {seatRun && <a href={seatRun}>Open assigned run ↗</a>}
            </div>
            <button type="button" className="fleet-history" onClick={() => setSelectedSeat(null)}>Close activity</button>
          </div>
          {!traffic.length ? <p className="fleet-empty">No handoffs for this seat in the current view.</p> :
            <ul className="fleet-seat-traffic">{traffic.map((route) => <li key={route.key}>
              <button className="fleet-history" type="button"
                onClick={() => { setSelectedSeat(null); setSelected(route.key); }}>
                {direction(route)} · {route.events.length}
              </button>
              <p>{short(route.events[0].message, 180)}</p>
            </li>)}</ul>}
        </section>}
        {focus && <section ref={details} className="fleet-selection" aria-label="Selected handoff messages">
          <div className="fleet-selection-title">
            <div><span className="fleet-kicker">{instanceLabel(focus.instance)} · {focus.historical ? "History" : "Current route"}</span>
              <strong>{direction(focus)}</strong></div>
            <button type="button" className="fleet-history" onClick={() => setSelected(null)}>Close messages</button>
          </div>
          <ul>
            {focus.events.map((event) => {
              const href = runUrl(focus.instance, event.run_id);
              return <li key={eventKey(event)}>
                <time dateTime={event.ts}>{formatClock(event.ts)}</time>
                <p>{event.message || "(No message text)"}</p>
                {href && <a href={`${href}#handoffs`}>Open run ↗</a>}
              </li>;
            })}
          </ul>
        </section>}
      </div>
    </section>
  );
}
