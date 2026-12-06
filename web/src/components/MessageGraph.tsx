import { Background, Controls, MarkerType, Position, ReactFlow, type Edge, type Node } from "@xyflow/react";
import { useState } from "react";
import type { Ev } from "../types";

function column(agent: string) {
  if (agent.includes("/prune")) return 0;
  if (agent === "strategize") return 1;
  if (agent.startsWith("build#")) return 2;
  if (agent.startsWith("verify:smoke")) return 3;
  if (agent === "verify:medium") return 4;
  if (agent.startsWith("red_team#")) return 5;
  if (agent === "red_team") return 6;
  if (agent === "verify:full") return 7;
  if (agent === "publish") return 8;
  return 9;
}

export function MessageGraph({ events }: { events: Ev[] }) {
  const [selected, setSelected] = useState<string | null>(null);
  const edges = new Map<string, { from: string; to: string; messages: Ev[] }>();
  for (const ev of events) {
    const { from_agent: from, to_agent: to } = ev.data;
    if (typeof from !== "string" || typeof to !== "string") continue;
    const key = JSON.stringify([from, to]);
    const edge = edges.get(key) ?? { from, to, messages: [] };
    edge.messages.push(ev);
    edges.set(key, edge);
  }
  const active = selected ? edges.get(selected) : undefined;
  const nodes: Node[] = [];
  const known = new Set<string>();
  const rows = new Map<number, number>();
  for (const { from, to } of edges.values()) {
    for (const id of [from, to]) {
      if (known.has(id)) continue;
      known.add(id);
      const x = column(id);
      const y = rows.get(x) ?? 0;
      rows.set(x, y + 1);
      nodes.push({
        id, data: { label: id }, position: { x: x * 190, y: y * 66 },
        sourcePosition: Position.Right, targetPosition: Position.Left,
      });
    }
  }
  const links: Edge[] = [...edges].map(([id, { from, to, messages }]) => ({
    id, source: from, target: to, label: messages.length,
    markerEnd: { type: MarkerType.ArrowClosed },
    style: { stroke: id === selected ? "#79c0ff" : "#8293a5", strokeWidth: 2 },
  }));
  return (
    <section className="card" id="handoffs" aria-labelledby="handoffs-title">
      <div className="card-title" id="handoffs-title">
        Directed handoffs <span className="muted">{events.length} messages</span>
      </div>
      {!edges.size && <div className="empty">No directed handoffs recorded for this run.</div>}
      {edges.size > 0 && <div className="handoff-flow">
        <ReactFlow nodes={nodes} edges={links} fitView minZoom={0.15}
          nodesDraggable={false} nodesConnectable={false}
          onEdgeClick={(_, edge) => setSelected(edge.id === selected ? null : edge.id)}>
          <Background gap={20} />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>}
      <div className="message-edges">
        {[...edges].map(([key, edge]) => (
          <button className="run-row message-edge" key={key} aria-pressed={key === selected}
            onClick={() => setSelected(key === selected ? null : key)}>
            <span className="mono">{edge.from}</span>
            <span className="badge">→ {edge.messages.length}</span>
            <span className="mono">{edge.to}</span>
          </button>
        ))}
      </div>
      {active && <ul className="reasons">
        {active.messages.map((message) => <li key={message.id}>
          <strong>{String(message.data.topic)}</strong> · {message.message}
          {(message.data.from_slot || message.data.to_slot) ? <span className="muted">
            {" "}({String(message.data.from_slot ?? "—")} → {String(message.data.to_slot ?? "—")})
          </span> : null}
        </li>)}
      </ul>}
    </section>
  );
}
