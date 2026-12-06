import { mergeFleetEvents } from "./fleetData";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { AgentSlot } from "../types";
import { eventKey, formatClock, runUrl, short, type FleetInstance } from "./fleetData";
import { fleetSeats, type FleetSeat, type SeatGroup, type SeatHandoff } from "./fleetSeats";
import "./fleet.css";

const desks = [
  { key: "lead", name: "Lead", tone: "gold" },
  { key: "builder", name: "Builders", tone: "blue" },
  { key: "strategist", name: "Strategy", tone: "violet" },
  { key: "verifier", name: "Checker", tone: "green" },
  { key: "red_team", name: "Red team", tone: "rust" },
  { key: "hub", name: "Hub", tone: "slate" },
  { key: "publisher", name: "Publishing", tone: "green" },
  { key: "writer", name: "Writing", tone: "slate" },
];

function deskOf(seat: FleetSeat) {
  const label = seat.role || seat.label;
  if (/^strateg/i.test(label)) return "strategist";
  if (/^(verify|verif|check)/i.test(label)) return "verifier";
  if (/^(red.team|review)/i.test(label)) return "red_team";
  if (/^(integrate|publish)/i.test(label)) return "publisher";
  if (/^build/i.test(label)) return "builder";
  if (/^writ/i.test(label)) return "writer";
  if (/^lead/i.test(label)) return "lead";
  return "hub";
}

const instanceLabel = ({ label, instance_id }: FleetInstance) => label ||
  (/^[0-9a-f]{24,}$/i.test(instance_id) ? `Instance ${instance_id.slice(0, 8)}` : instance_id);

function endpointLabel(seat: FleetSeat) {
  return seat.kind === "stage" ? `${seat.label} [stage]` : seat.label;
}

const direction = ({ from, to }: SeatHandoff) => `${endpointLabel(from)} → ${endpointLabel(to)}`;

function seatPhase(seat: FleetSeat) {
  const actual = seat.kind === "seat";
  const working = actual && seat.status === "working";
  return actual ? working ? "Working" : seat.status === "resting" ? "Available" : seat.status ?? "Status unknown"
    : seat.kind === "recorded" ? "Recorded seat · status unknown"
      : seat.kind === "stage" ? "Stage · seat not recorded" : "Endpoint not recorded";
}

function DeskScene({ group, selectedSeat, selection, onSeat, onRoute }: {
  group: SeatGroup; selectedSeat: string | null; selection?: SeatHandoff;
  onSeat: (seat: string) => void; onRoute: (key: string) => void;
}) {
  const scene = useRef<HTMLDivElement>(null);
  const [wires, setWires] = useState<Record<string, { path: string; x: number; y: number }>>({});
  const geometryKey = JSON.stringify([group.seats.map(s => s.id), group.routes.map(r => r.key)]);
  const geometryRoutes = useRef(group.routes);
  useLayoutEffect(() => { geometryRoutes.current = group.routes; }, [group.routes]);
  useLayoutEffect(() => {
    const root = scene.current!;
    const endpoint = (seat: FleetSeat) =>
      root.querySelector<HTMLElement>(`[data-seat-id="${CSS.escape(seat.id)}"]`) ??
      root.querySelector<HTMLElement>(`[data-desk="${deskOf(seat)}"]`);
    const pairs = new Map<string, number>();
    const connections = geometryRoutes.current.flatMap(route => {
      const from = endpoint(route.from), to = endpoint(route.to);
      if (!from || !to) return [];
      const pair = [from.dataset.seatId ?? from.dataset.desk, to.dataset.seatId ?? to.dataset.desk].sort();
      const key = JSON.stringify(pair);
      const lane = pairs.get(key) ?? 0;
      pairs.set(key, lane + 1);
      return [{ route, from, to, lane }];
    });
    function measure() {
      const bounds = root.getBoundingClientRect();
      const next: typeof wires = {};
      for (const { route, from, to, lane } of connections) {
        const a = from.getBoundingClientRect(), b = to.getBoundingClientRect();
        const x = (a.left + a.right) / 2 - bounds.left, y = (a.top + a.bottom) / 2 - bounds.top;
        const tx = (b.left + b.right) / 2 - bounds.left, ty = (b.top + b.bottom) / 2 - bounds.top;
        const left = tx < x;
        const offset = 30 + (lane % 2 ? -1 : 1) * Math.ceil(lane / 2) * 26;
        if (from === to || Math.abs(tx - x) < 6) {
          const room = Math.min(x, tx) > bounds.width / 2 ? -1 : 1;
          const bend = (Math.max(a.width, b.width) / 2 + 24 + lane * 22) * room;
          const loop = from === to;
          const start = y - (loop ? 11 : 0), end = ty + (loop ? 11 : 0);
          next[route.key] = {
            path: `M ${x} ${start} C ${x + bend} ${start - (loop ? 18 : 0)} ${tx + bend} ${end + (loop ? 18 : 0)} ${tx} ${end}`,
            x: (x + tx) / 2 + bend * .75, y: (start + end) / 2,
          };
        } else {
          const sx = x + (left ? -1 : 1) * a.width / 2;
          const ex = tx + (left ? 1 : -1) * b.width / 2;
          const cx = (sx + ex) / 2, cy = Math.max(14, (y + ty) / 2 - offset);
          next[route.key] = {
            path: `M ${sx} ${y} Q ${cx} ${cy} ${ex} ${ty}`,
            x: cx, y: (y + 2 * cy + ty) / 4,
          };
        }
      }
      setWires(next);
    }
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(root);
    root.querySelectorAll(".fleet-role-desk, .fleet-map-seat").forEach(el => observer.observe(el));
    return () => observer.disconnect();
  }, [geometryKey]);

  return <div className="fleet-scene fleet-desk-map" ref={scene}>
    <svg className="fleet-wires" aria-hidden="true">
      {group.routes.map(route => {
        const wire = wires[route.key];
        if (!wire) return null;
        const active = selection?.key === route.key;
        return <g key={route.key} data-tone={route.historical ? "old" : "recent"} data-selected={active}>
          <path className="fleet-wire-hit" d={wire.path} onClick={() => onRoute(route.key)} />
          <path className="fleet-wire-stroke" d={wire.path} />
          {active && <circle className="fleet-route-bead" r="2.5" fill="currentColor">
            <animateMotion path={wire.path} dur="3s" repeatCount="indefinite" />
          </circle>}
        </g>;
      })}
    </svg>
    {group.routes.map(route => {
      const wire = wires[route.key];
      if (!wire) return null;
      const label = `${direction(route)} · ${route.events.length} ${route.events.length === 1 ? "message" : "messages"}`;
      return <button type="button" className="fleet-edge fleet-wire-count" key={route.key}
        style={{ left: wire.x, top: wire.y }}
        data-from-seat={route.from.id} data-to-seat={route.to.id}
        data-from-kind={route.from.kind} data-to-kind={route.to.kind} aria-pressed={selection?.key === route.key}
        title={label} aria-label={label} onClick={() => onRoute(route.key)}>
        {route.events.length}
      </button>;
    })}
    {desks.map(desk => {
      const seats = group.seats.filter(s => s.kind === "seat" && deskOf(s) === desk.key);
      const hasEndpoint = group.routes.some(r => deskOf(r.from) === desk.key || deskOf(r.to) === desk.key);
      if (!seats.length && !hasEndpoint && desk.key !== "verifier") return null;
      return <div className="fleet-role-desk" data-desk={desk.key} data-tone={desk.tone} key={desk.key}
        style={{ gridArea: desk.key }}>
        {desk.key === "verifier" && <div className="fleet-checker-disc" aria-hidden="true">VERIFY</div>}
        <div className="fleet-desk-kicker">{desk.name}</div>
        {seats.map(seat => <button key={seat.id} type="button" className="fleet-seat fleet-map-seat"
          data-seat-id={seat.id} data-seat-kind={seat.kind} data-seat-role={seat.role}
          data-seat-name={seat.label} data-seat-state={seat.status} aria-pressed={selectedSeat === seat.id}
          aria-label={`Show activity for ${seat.label}`} onClick={() => onSeat(seat.id)}>
          <strong><span aria-hidden="true" />{seat.label}</strong>
          <small title={seat.node || seatPhase(seat)}>{seatPhase(seat)}{seat.status === "working" && seat.node && ` · ${seat.node}`}</small>
        </button>)}
      </div>;
    })}
  </div>;
}

export function FleetGraph({ instances, status, sharedIdle = [], sharedSlots, title = "Fleet topology", sectionId, showOrder = true }: {
  instances: FleetInstance[]; status?: string; sharedIdle?: AgentSlot[]; sharedSlots?: AgentSlot[];
  title?: string; sectionId?: string; showOrder?: boolean;
}) {
  const canvas = useRef<HTMLDivElement>(null);
  const details = useRef<HTMLElement>(null);
  const uid = useId().replace(/[^a-z0-9]/gi, "");
  const [includeHistory, setHistory] = useState<boolean | null>(null);
  const lastRun = sectionId === "fleet-topology" && instances.length === 1 && !instances[0].active_runs?.length
    ? mergeFleetEvents(instances[0].handoffs || [])[0]?.run_id : undefined;
  const history = includeHistory ?? !!lastRun;
  const displayed = includeHistory === null && lastRun ? instances.map(i => ({
    ...i, handoffs: i.handoffs?.filter(e => e.run_id === lastRun),
  })) : instances;
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedSeat, setSelectedSeat] = useState<string | null>(null);
  const groups = fleetSeats(displayed, sharedSlots ?? sharedIdle, history);
  const routes = groups.flatMap(group => group.routes);
  const focus = routes.find(({ key }) => key === selected);
  const seatGroup = groups.find(({ seats }) => seats.some(({ id }) => id === selectedSeat));
  const seat = seatGroup?.seats.find(({ id }) => id === selectedSeat);
  const seatRun = seat?.runId && seatGroup?.instance?.active_runs?.some(({ id }) => id === seat.runId)
    ? runUrl(seatGroup.instance, seat.runId) : undefined;
  const traffic = seat ? routes.filter(({ from, to }) => from.id === seat.id || to.id === seat.id) : [];
  const titleId = sectionId ? `${sectionId}-title` : `fleet-topology-title-${uid}`;
  const canvasTitle = title === "Fleet topology" ? "Fleet topology canvas" : `${title} canvas`;

  function openRoute(key: string) {
    setSelectedSeat(null);
    setSelected(current => current === key ? null : key);
  }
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
        {groups.length > 0 && <div className="fleet-scroll" tabIndex={0} aria-label="Scroll across to see individual seats">
          <div className="fleet-grid">
            {groups.map(group => {
              const instance = group.instance;
              const active = instance?.status === "online" ? instance.active_runs ?? [] : [];
              const capacity = Object.values(instance?.capacities ?? {}).reduce((total, count) => total + count, 0);
              const reported = group.seats.filter(({ kind }) => kind === "seat").length;
              return (
                <article className="fleet-instance" key={group.key}
                  data-instance={instance?.instance_id} data-group={group.key}>
                  <header className="fleet-instance-heading">
                    {instance ? <a href={instance.dashboard_url} title={instance.instance_id}>{instanceLabel(instance)} <span aria-hidden="true">↗</span></a>
                      : <strong>Shared execution pool</strong>}
                    <span className="fleet-instance-state" data-online={instance ? instance.status === "online" : undefined}>
                      {!instance ? "Not assigned to a project" : instance.status === "offline" ? "Offline · retrying"
                        : instance.status === "disabled" ? "Disabled"
                          : active.length ? `${active.length} active run${active.length === 1 ? "" : "s"}` : "No active runs"}
                    </span>
                    {group.routes.length > 0 && <span className="fleet-route-total">
                      {group.routes.length} message {group.routes.length === 1 ? "route" : "routes"}
                    </span>}
                    {showOrder && active.slice(0, 1).map((run) => <a className="fleet-current-order" href={instance && runUrl(instance, run.id)} key={run.id}>
                      {short(run.goal, 140) || run.status.replace(/_/g, " ")}
                    </a>)}
                    {capacity > reported && instance?.status === "online" && <span className="fleet-instance-state">
                      {reported} of {capacity} named seats reported
                    </span>}
                  </header>
                  {(group.seats.length > 0 || group.routes.length > 0) && <DeskScene group={group}
                    selectedSeat={selectedSeat} selection={group.routes.find(r => r.key === selected)}
                    onSeat={id => { setSelected(null); setSelectedSeat(selectedSeat === id ? null : id); }}
                    onRoute={openRoute} />}

        {focus && group.routes.includes(focus) && <section ref={details} className="fleet-selection" aria-label="Selected handoff messages">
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

      </div>
    </section>
  );
}
