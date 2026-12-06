import {
  Background,
  Controls,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
} from "@xyflow/react";
import { useMemo } from "react";
import { Link, useNavigate } from "react-router-dom";
import { aggregateHandoffs, preview } from "../handoffs";
import type { StreamStatus } from "../hooks";
import type { Ev } from "../types";

function column(agent: string) {
  if (agent.includes("/prune")) return 0;
  if (agent.startsWith("strategize")) return 1;
  if (agent.startsWith("build#")) return 2;
  if (agent.startsWith("verify:smoke")) return 3;
  if (agent === "verify:medium") return 4;
  if (agent.startsWith("red_team#")) return 5;
  if (agent === "red_team") return 6;
  if (agent === "verify:full") return 7;
  if (agent === "publish") return 8;
  return 9;
}

export function HandoffTopology({
  project,
  events,
  title = "Directed handoffs",
  id,
  loading = false,
  error,
  embedded = false,
  streamStatus,
}: {
  project: string;
  events: Ev[];
  title?: string;
  id?: string;
  loading?: boolean;
  error?: string;
  embedded?: boolean;
  streamStatus?: StreamStatus;
}) {
  const navigate = useNavigate();
  const edges = useMemo(() => aggregateHandoffs(events), [events]);

  const { nodes, links } = useMemo(() => {
    const nodes: Node[] = [];
    const known = new Set<string>();
    const rows = new Map<number, number>();
    for (const { from, to } of edges) {
      for (const agent of [from, to]) {
        if (known.has(agent)) continue;
        known.add(agent);
        const x = column(agent);
        const y = rows.get(x) ?? 0;
        rows.set(x, y + 1);
        nodes.push({
          id: agent,
          data: { label: agent },
          position: { x: x * 180, y: y * 64 },
          sourcePosition: Position.Right,
          targetPosition: Position.Left,
        });
      }
    }
    const links: Edge[] = edges.map((edge) => ({
      id: edge.id,
      source: edge.from,
      target: edge.to,
      label: `${edge.count} msg · ${preview(edge.latest.message, 34)}`,
      markerEnd: { type: MarkerType.ArrowClosed },
      animated: edge.latest.run_id === edges[0]?.latest.run_id,
      style: { stroke: "#8293a5", strokeWidth: 2 },
      labelStyle: { fill: "#c3cedb", fontSize: 9 },
      labelBgStyle: { fill: "#0b0f14", fillOpacity: 0.92 },
    }));
    return { nodes, links };
  }, [edges]);

  const titleId = id ? `${id}-title` : undefined;
  return (
    <section
      id={id}
      className={`handoff-card${embedded ? " embedded" : " card"}`}
      aria-labelledby={titleId}
    >
      <div className="card-title" id={titleId}>
        <span>{title}</span>
        {streamStatus && (
          <span role="status" className={streamStatus === "Connected" ? "live on" : "live"}>
            {streamStatus}
          </span>
        )}
        <span className="muted mono">
          {project} · {edges.length} route{edges.length === 1 ? "" : "s"} · {events.length} message
          {events.length === 1 ? "" : "s"}
        </span>
      </div>

      {error && <div className="err small">{error}</div>}

      {loading && !edges.length && (
        <div className="empty" role="status">loading handoffs for {project}…</div>
      )}

      {!loading && !error && !edges.length && (
        <div className="empty" role="status">
          No directed handoffs recorded for {project} yet. A real agent-to-agent message will
          appear here on the next refresh.
        </div>
      )}

      {edges.length > 0 && (
        <>
          <div
            className="handoff-flow"
            role="group"
            aria-label={`${edges.length} directed handoff routes for ${project}`}
          >
            <ReactFlow
              nodes={nodes}
              edges={links}
              fitView
              minZoom={0.15}
              nodesDraggable={false}
              nodesConnectable={false}
              onEdgeClick={(_, edge) => {
                const match = edges.find((item) => item.id === edge.id);
                if (match) navigate(`/r/${match.latest.run_id}#handoffs`);
              }}
            >
              <Background gap={20} />
              <Controls showInteractive={false} />
            </ReactFlow>
          </div>

          <ul className="handoff-edges" aria-label={`${project} handoff details`}>
            {edges.map((edge) => (
              <li key={edge.id}>
                <Link
                  className="handoff-edge"
                  to={`/r/${edge.latest.run_id}#handoffs`}
                  aria-label={`Open ${project} details for ${edge.from} to ${edge.to}, ${edge.count} messages`}
                >
                  <span className="handoff-route">
                    <span className="mono">{edge.from}</span>
                    <span className="badge">→ {edge.count}</span>
                    <span className="mono">{edge.to}</span>
                  </span>
                  <span className="handoff-latest">{preview(edge.latest.message, 160)}</span>
                  <span className="muted mono small">
                    latest · run {edge.latest.run_id} · {new Date(edge.latest.ts).toLocaleTimeString()}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
