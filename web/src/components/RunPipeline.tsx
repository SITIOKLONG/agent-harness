import type { NodeRun } from "../types";
import { Pill } from "./Pill";

export function RunPipeline({ nodes }: { nodes: NodeRun[] }) {
  if (!nodes.length) return <div className="empty">no nodes yet</div>;
  return (
    <div className="pipe">
      {nodes.map((n, i) => (
        <div className="pipe-item" key={n.id}>
          <div className={`pipe-node ${n.status}`}>
            <div className="pn-top">
              <span className="pn-name">{n.name}</span>
              <Pill status={n.status} />
            </div>
            <div className="pn-sub">{n.role || "—"}</div>
            {n.score !== null && n.score !== undefined && (
              <div className="pn-score">score {Number(n.score).toFixed(4)}</div>
            )}
          </div>
          {i < nodes.length - 1 && <div className="arrow">→</div>}
        </div>
      ))}
    </div>
  );
}
