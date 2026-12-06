import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api";
import type { SelfReviewRun } from "../types";

const when = (value: string) => new Date(value).toLocaleString();

function source(run: SelfReviewRun) {
  return `${run.trigger} · ${run.approved_revision ? run.approved_revision.slice(0, 12) : "no approved revision yet"}`;
}

export function SelfReview({ project }: { project: string }) {
  const queryKey = ["self-review", project];
  const qc = useQueryClient();
  const status = useQuery({ queryKey, queryFn: () => api.selfReview(project), refetchInterval: 2500 });
  const pause = useMutation({
    mutationFn: (paused: boolean) => api.pauseSelfReview(paused, project),
    onSuccess: () => qc.invalidateQueries({ queryKey }),
  });
  const data = status.error ? undefined : status.data;
  return (
    <section className="card" aria-label="Proactive red-team self-review">
      <div className="card-title">Proactive red-team self-review</div>
      <p className="muted">Read-only project checks. Separate from candidate approval.</p>
      {!data && !status.error && <p>Loading review status…</p>}
      {data && <>
        <p>Last review{data.last
          ? ` · ${data.last.outcome.replaceAll("_", " ")} · ${source(data.last)} · ${when(data.last.finished_at!)} · ${data.last.findings_added} new of ${data.last.findings_seen} findings`
          : " · none yet"}</p>
        {data.active && <p>In flight · {source(data.active)} · started {when(data.active.started_at)}</p>}
        <p>Next due · {data.paused ? "paused" : data.publish_pending
          ? (data.active ? "publish queued behind the current review" : "publish queued")
          : data.next_due ? when(data.next_due) : "scheduler not initialized"}</p>
        <p className="muted">Every {data.interval_s}s · {data.timeout_s}s review limit · {data.model_call_budget} model calls</p>
        <button className="btn" disabled={pause.isPending}
          onClick={() => pause.mutate(!data.paused)}>
          {data.paused ? "Resume self-review" : "Pause self-review"}
        </button>
        {data.paused && data.active && <p className="muted">The current review will finish.</p>}
      </>}
      {(status.error || pause.error) && <p className="err small">{String(status.error || pause.error)}</p>}
    </section>
  );
}
