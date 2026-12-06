import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Pill } from "./Pill";

const name: Record<string, string> = {
  require_focused_proof: "Check for executed acceptance proof before publishing",
  proof_first_trial: "Reproduce the gap before changing the implementation",
};

export function EvolutionPanel({ project }: { project: string }) {
  const qc = useQueryClient();
  const queryKey = ["evolution", project];
  const q = useQuery({ queryKey, queryFn: () => api.evolution(project), refetchInterval: 5000 });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 3000 });
  const lead = agents.data?.slots.find((slot) => slot.role === "lead");
  const rollback = useMutation({
    mutationFn: (id: number) => api.rollbackPolicy(project, id),
    onSuccess: () => { void qc.invalidateQueries({ queryKey }); },
  });
  return (
    <section className="roadmap" aria-label="Lead and Red team learning">
      <div className="card-title">Lead and Red team learning
        {lead && <Pill status={lead.status} />}
      </div>
      <p className="small muted">
        {lead?.status === "working" ? "Lead is planning, dispatching, or reviewing evidence." :
          lead ? "Lead is available for the next decision." : "Lead seat status is not available."}
        {lead?.run_id && lead.node !== "lead:plan" && <Link className="link" to={`/r/${lead.run_id}`}> View current lead work</Link>}
      </p>
      {q.data?.audit && (
        <p className="small muted">
          Red-team control audit · {q.data.audit.checked_items} checked · {q.data.audit.findings.length} findings
        </p>
      )}
      {q.data && !q.data.policies.length && <p className="small muted">
        No policy changes yet. The next proposal needs recorded outcomes, not just activity.
      </p>}
      {(q.data?.policies ?? []).map((p) => (
        <div className="roadmap-item" key={p.id}>
          <div className="row">
            <strong>{p.role === "lead" ? "Lead" : "Red team"} · {name[p.rule] ?? p.rule}</strong>
            <Pill status={p.status} />
          </div>
          {p.evidence.baseline_misses !== undefined && <p className="small muted">
            Held-out replay: {p.evidence.baseline_misses} → {p.evidence.candidate_misses} missed cases ·
            {" "}{p.evidence.false_blocks} false blocks
          </p>}
          {(p.evidence.held_out ?? p.evidence.incumbent_failures ?? []).map((id) => (
            <Link className="small link" key={id} to={`/r/${id}`}>Evidence {id}</Link>
          ))}
          {p.evidence.canary_run && <Link className="small link" to={`/r/${p.evidence.canary_run}`}>Canary result</Link>}
          {["promoted", "trial"].includes(p.status) && <button className="btn" disabled={rollback.isPending}
            onClick={() => rollback.mutate(p.id)}>Roll back policy</button>}
        </div>
      ))}
      {(q.error || rollback.error) && <p className="err small">{String(q.error || rollback.error)}</p>}
    </section>
  );
}
