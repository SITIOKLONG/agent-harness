import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api";
import { Pill } from "../components/Pill";
import { RunView } from "../components/RunView";

export default function Project() {
  const { name = "" } = useParams();
  const qc = useQueryClient();
  const [goal, setGoal] = useState("");
  const [selected, setSelected] = useState<string | null>(null);

  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const project = (projects.data ?? []).find((p) => p.name === name);

  const runs = useQuery({
    queryKey: ["runs", name],
    queryFn: () => api.runs(name),
    refetchInterval: 4000,
  });

  useEffect(() => {
    if (!selected && runs.data?.length) setSelected(runs.data[0].id);
  }, [runs.data, selected]);

  const start = useMutation({
    mutationFn: () => api.start(name, goal || "improve the measured score"),
    onSuccess: (run) => {
      setSelected(run.id);
      setGoal("");
      qc.invalidateQueries({ queryKey: ["runs", name] });
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
  });

  return (
    <>
      <section className="hero small">
        <div>
          <div className="eyebrow">project</div>
          <h1>{name}</h1>
          <p className="muted hero-sub">{project?.description || "project profile"}</p>
        </div>
        <div className="hero-right">
          {project && <Pill status={project.enabled ? "enabled" : "disabled"} />}
          <div className="badges">
            <span className="badge">{project?.backend ?? "—"}</span>
            <span className="badge">{project?.worktree ?? "—"}</span>
          </div>
        </div>
      </section>

      <section className="card">
        <div className="card-title">Start a run</div>
        <div className="row">
          <input
            className="input"
            placeholder="goal, e.g. lower fz_rmse without touching the verifier"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !start.isPending) start.mutate();
            }}
          />
          <button className="btn" disabled={start.isPending} onClick={() => start.mutate()}>
            {start.isPending ? "starting…" : "start"}
          </button>
        </div>
        {start.error && <div className="err small">{String(start.error)}</div>}
      </section>

      <div className="project-grid">
        <section className="card runs-list">
          <div className="card-title">Runs</div>
          {(runs.data ?? []).map((r) => (
            <button
              key={r.id}
              className={`run-row ${selected === r.id ? "active" : ""}`}
              onClick={() => setSelected(r.id)}
            >
              <div className="rr-top">
                <span className="mono">{r.id}</span>
                <Pill status={r.status} />
              </div>
              <div className="rr-goal">{r.goal}</div>
              <div className="rr-time muted">{new Date(r.created_at).toLocaleString()}</div>
            </button>
          ))}
          {!runs.data?.length && <div className="empty">no runs yet</div>}
        </section>

        <section>
          {selected ? (
            <RunView runId={selected} />
          ) : (
            <div className="card empty">select a run, or start one above.</div>
          )}
        </section>
      </div>
    </>
  );
}
