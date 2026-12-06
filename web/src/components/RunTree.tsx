import type { Run } from "../types";
import { Pill } from "./Pill";

export function RunTree({ runs, selected, onSelect }: {
  runs: Run[];
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const ids = new Set(runs.map((run) => run.id));
  const children = new Map<string | null, Run[]>();
  for (const run of [...runs].reverse()) {
    const parent = run.parent_id && ids.has(run.parent_id) ? run.parent_id : null;
    children.set(parent, [...(children.get(parent) ?? []), run]);
  }
  const seen = new Set<string>();

  function branch(run: Run) {
    if (seen.has(run.id)) return null;
    seen.add(run.id);
    const descendants = (children.get(run.id) ?? []).map(branch);
    return (
      <li key={run.id}>
        <button className={`run-row ${selected === run.id ? "active" : ""}`}
          aria-current={selected === run.id ? "true" : undefined} onClick={() => onSelect(run.id)}>
          <div className="rr-top"><span className="mono">{run.id}</span><Pill status={run.status} /></div>
          <div className="rr-goal">{run.goal}</div>
          {typeof run.cost.backtracked_from === "string" &&
            <div className="rr-time muted">Alternative to {run.cost.backtracked_from}</div>}
          {typeof run.cost.base_ref === "string" &&
            <div className="rr-time muted">Base {run.cost.base_ref.slice(0, 10)}</div>}
        </button>
        {descendants.length > 0 && <ul>{descendants}</ul>}
      </li>
    );
  }

  const roots = (children.get(null) ?? []).map(branch);
  const unlinked = runs.filter((run) => !seen.has(run.id)).map(branch);
  return <ul className="run-tree">{roots}{unlinked}</ul>;
}
