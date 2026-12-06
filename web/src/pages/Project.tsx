import { CampaignRoadmap } from "../components/CampaignRoadmap";
import { DeploymentPanel } from "../components/DeploymentPanel";
import { EvolutionPanel } from "../components/EvolutionPanel";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useLocation, useParams } from "react-router-dom";
import { Link } from "react-router-dom";
import { api } from "../api";
import { Pill } from "../components/Pill";
import { ProjectQueue } from "../components/ProjectQueue";
import { ProjectSwarm } from "../components/ProjectSwarm";
import { SelfReview } from "../components/SelfReview";
import { RunTree } from "../components/RunTree";
import { RunView } from "../components/RunView";

export default function Project() {
  const { name = "" } = useParams();
  const { hash } = useLocation();
  const qc = useQueryClient();
  const [goal, setGoal] = useState("");
  const [parentId, setParentId] = useState("");
  const [follow, setFollow] = useState(true);
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const project = (projects.data ?? []).find((p) => p.name === name);
  const selfProject = project?.rsi_enabled ?? name === "agent-harness";
  const campaign = useQuery({
    queryKey: ["rsi"],
    queryFn: api.campaign,
    enabled: selfProject,
    refetchInterval: 2500,
  });
  const active = campaign.data?.status === "running" || campaign.data?.status === "stopping";
  const [selected, setSelected] = useState<string | null>(null);

  const runs = useQuery({
    queryKey: ["runs", name],
    queryFn: () => api.lineage(name),
    refetchInterval: 4000,
  });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 3000 });

  useEffect(() => {
    if (!selected && runs.data?.length) setSelected(runs.data[0].id);
  }, [runs.data, selected]);

  useEffect(() => { setSelected(null); setParentId(""); setFollow(true); }, [name]);
  useEffect(() => {
    if (project && hash === "#policy-evolution") document.getElementById("policy-evolution")?.scrollIntoView();
  }, [hash, project]);

  const liveRun = selfProject ? (runs.data ?? []).find((run) =>
    run.cost.rsi_id === campaign.data?.id && run.cost.rsi_iteration === campaign.data?.iteration &&
    ["running", "queued", "waiting_approval"].includes(run.status)
  )?.id ?? campaign.data?.current_run : null;
  useEffect(() => {
    if (follow && liveRun && active) setSelected(liveRun);
  }, [active, follow, liveRun]);

  const startCampaign = useMutation({
    mutationFn: () => api.startCampaign(
      goal.trim() || `Identify and verify the most consequential improvement for ${name}.`, parentId,
    ),
    onSuccess: (value) => { setFollow(true); qc.setQueryData(["rsi"], value); },
  });
  const stopCampaign = useMutation({
    mutationFn: (id: string) => api.stopCampaign(id),
    onSuccess: (value) => qc.setQueryData(["rsi"], value),
  });

  const start = useMutation({
    mutationFn: () => api.start(name, goal || "improve the measured score", parentId),
    onSuccess: (run) => {
      setFollow(false);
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
          <Link className="link" to={`/p/${encodeURIComponent(name)}/library`}>Results library</Link>
          {project && selfProject && <Link className="link" to="#deployment">Deployments</Link>}
          <div className="badges">
            <span className="badge">{project?.backend ?? "—"}</span>
            <span className="badge">{project?.worktree ?? "—"}</span>
            {(project?.backtrack_limit ?? 0) > 0 &&
              <span className="badge">{project?.backtrack_limit} automatic alternatives</span>}
          </div>
        </div>
      </section>

      <ProjectSwarm key={name} project={name} runs={runs.data ?? []} agents={agents.data} />
      {project && <EvolutionPanel project={name} lead={agents.data?.slots.find((slot) =>
        slot.role === "lead" && slot.status === "working" &&
        (runs.data?.some((run) => run.id === slot.run_id) || (selfProject && slot.node === "lead:plan")))} />}
      {project && selfProject && <DeploymentPanel key={name} project={name} />}
      <ProjectQueue key={name} project={name} enabled={!!project?.enabled} />

      {selfProject && <SelfReview key={name} project={name} />}

      {selfProject && (
        <section className="card rsi-control" aria-label="Improvement campaign">
          <div className="card-title">Improvement campaign
            <Pill status={campaign.data?.status ?? "idle"} />
          </div>
          <p className="muted">{campaign.data?.note ||
            "The Lead works through a finite roadmap. Only accepted milestones advance its base."}</p>
          {campaign.data?.iteration ? <div className="muted">Round {campaign.data.iteration}</div> : null}
          <div className="row">
            <button className="btn" disabled={active || startCampaign.isPending || !project?.enabled}
              onClick={() => startCampaign.mutate()}>Start campaign</button>
            {active && campaign.data && <button className="btn danger"
              disabled={campaign.data.status === "stopping" || stopCampaign.isPending}
              onClick={() => stopCampaign.mutate(campaign.data!.id)}>Stop after current round</button>}
            {liveRun && <button className="btn" onClick={() => { setFollow(true); setSelected(liveRun); }}>
              Follow current run
            </button>}
            {campaign.data?.last_published &&
              <button className="btn" onClick={() => {
                setFollow(false);
                setSelected(campaign.data!.last_published);
              }}>Last published</button>}
          </div>
          {campaign.data && <CampaignRoadmap key={campaign.data.id} campaign={campaign.data} />}
          {(campaign.error || startCampaign.error || stopCampaign.error) &&
            <div className="err small">{String(campaign.error || startCampaign.error || stopCampaign.error)}</div>}
        </section>
      )}

      <section className="card">
        <div className="card-title">{selfProject ? "Goal and branch base" : "Start a run"}</div>
        <div className="row">
          <input
            className="input"
            placeholder="goal, e.g. lower fz_rmse without touching the verifier"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !start.isPending && project?.enabled) start.mutate();
            }}
          />
          {project?.worktree === "git" && (
            <select className="input" aria-label="Branch base" value={parentId}
              onChange={(e) => setParentId(e.target.value)}>
              <option value="">Current Git HEAD</option>
              {(runs.data ?? []).filter((r) => r.status === "merged" && r.cost.published_ref).map((r) =>
                <option key={r.id} value={r.id}>Published run {r.id}</option>
              )}
            </select>
          )}
          <button className="btn" disabled={start.isPending || !project?.enabled} onClick={() => start.mutate()}>
            {start.isPending ? "starting…" : "Start one run"}
          </button>
        </div>
        {start.error && <div className="err small">{String(start.error)}</div>}
      </section>

      <div className="project-grid">
        <section className="card runs-list">
          <div className="card-title">Run tree</div>
          {runs.error && <div className="err small">{String(runs.error)}</div>}
          <RunTree runs={runs.data ?? []} selected={selected} onSelect={(id) => { setFollow(false); setSelected(id); }} />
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
