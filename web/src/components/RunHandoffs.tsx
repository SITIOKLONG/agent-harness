import { Link } from "react-router-dom";
import { aggregateHandoffs } from "../handoffs";
import type { Ev } from "../types";

export function RunHandoffs({ events, project }: { events: Ev[]; project: string }) {
  const routes = aggregateHandoffs(events);
  return (
    <section className="card" id="handoffs" aria-labelledby="handoffs-title">
      <div className="card-title" id="handoffs-title">
        Handoff history <span className="muted">{events.length} messages</span>
      </div>
      <Link className="link small" to={`/p/${encodeURIComponent(project)}#fleet-topology`}>
        Open project Fleet topology ↗
      </Link>
      {!routes.length && <div className="empty">No directed handoffs recorded for this run.</div>}
      {routes.map(route => (
        <details key={route.id} className="run-handoff-route">
          <summary>{route.from} to {route.to} · {route.count} {route.count === 1 ? "message" : "messages"}</summary>
          <ul className="reasons">
            {route.messages.map(message => <li key={message.id}>
              <strong>{String(message.data.topic ?? "")}</strong> {message.message}
              {Boolean(message.data.from_slot || message.data.to_slot) && <small className="muted">
                {" "}({String(message.data.from_slot ?? route.from)} to {String(message.data.to_slot ?? route.to)})
              </small>}
            </li>)}
          </ul>
        </details>
      ))}
    </section>
  );
}
