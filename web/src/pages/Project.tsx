import { CampaignRoadmap } from "../components/CampaignRoadmap";
import { DeploymentPanel } from "../components/DeploymentPanel";
import { EvolutionPanel } from "../components/EvolutionPanel";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "../api";
import { Pill } from "../components/Pill";
import { ProjectQueue } from "../components/ProjectQueue";
import { ProjectSwarm } from "../components/ProjectSwarm";
import { SelfReview } from "../components/SelfReview";
import { RunTree } from "../components/RunTree";


export default function Project() {
  const { name = "" } = useParams();
  const { hash } = useLocation();
  const qc = useQueryClient();
  const [goal, setGoal] = useState("");
  const [parentId, setParentId] = useState("");
  const navigate = useNavigate();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const project = (projects.data ?? []).find((p) => p.name === name);
  const research = project?.workflow === "paired-research";
  const canStart = project?.enabled && (!research || project.research_ready);
  const selfProject = project?.rsi_enabled ?? name === "agent-harness";
  const campaign = useQuery({
    queryKey: ["rsi"],
    queryFn: api.campaign,
    enabled: selfProject,
    refetchInterval: 2500,
  });
  const active = campaign.data?.status === "running" || campaign.data?.status === "stopping";


  const runs = useQuery({
    queryKey: ["runs", name],
    queryFn: () => api.lineage(name),
    refetchInterval: 4000,
  });
  const agents = useQuery({ queryKey: ["project-agents", name], queryFn: () => api.projectAgents(name), refetchInterval: 3000 });

  const section = hash === "#deployment" && selfProject ? "release"
    : hash.startsWith("#policy-") || hash === "#self-review" ? "learning"
    : ["#task-queue", "#campaign-lead", "#work", "#run-tree"].includes(hash) ? "work" : "team";
  useEffect(() => { setParentId(""); setGoal(""); }, [name]);
  useEffect(() => {
    if (hash && project) document.getElementById(hash.slice(1))?.scrollIntoView({ block: "nearest" });
  }, [hash, project]);

  const liveRun = selfProject ? (runs.data ?? []).find((run) =>
    run.cost.rsi_id === campaign.data?.id && run.cost.rsi_iteration === campaign.data?.iteration &&
    ["running", "queued", "waiting_approval"].includes(run.status)
  )?.id ?? campaign.data?.current_run : null;
  const startCampaign = useMutation({
    mutationFn: () => api.startCampaign(
      goal.trim() || `Identify and verify the most consequential improvement for ${name}.`, parentId,
    ),
    onSuccess: (value) => qc.setQueryData(["rsi"], value),
  });
  const stopCampaign = useMutation({
    mutationFn: (id: string) => api.stopCampaign(id),
    onSuccess: (value) => qc.setQueryData(["rsi"], value),
  });

  const start = useMutation({
    mutationFn: () => api.start(name, goal.trim() || (research ? "" : "improve the measured score"), parentId),
    onSuccess: (run) => {
      navigate(`/r/${encodeURIComponent(run.id)}`);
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
          <a className="link" href="/rsi-architecture.html">Workflow design</a>
          <Link className="link" to={`/p/${encodeURIComponent(name)}/library`}>Results library</Link>
        </div>
      </section>

      <nav className="project-sections" aria-label="Project views">
        {([["team", "#fleet-topology", "Team"], ["work", "#work", "Work"],
          ["learning", "#policy-evolution", "Lead & Red Team"],
          ...(selfProject ? [["release", "#deployment", "Releases"]] : [])]).map(([key, to, label]) =>
          <Link key={key} to={to} aria-current={section === key ? "page" : undefined}>{label}</Link>)}
      </nav>
      {section === "team" && <ProjectSwarm key={name} project={name} enabled={project?.enabled}
        runs={runs.data ?? []} agents={agents.data} />}
      {section === "learning" && project && <>
        <EvolutionPanel project={name} lead={agents.data?.slots.find((slot) =>
          slot.role === "lead" && slot.status === "working" &&
          (runs.data?.some((run) => run.id === slot.run_id) || (selfProject && slot.node === "lead:plan")))} />
        {selfProject && <div id="self-review"><SelfReview key={name} project={name} /></div>}
      </>}
      {section === "release" && project && selfProject && <DeploymentPanel key={name} project={name} />}
      {section === "work" && <div id="work">
      <ProjectQueue key={name} project={name} enabled={!!canStart} />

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
            {liveRun && active && <Link className="btn" to={`/r/${liveRun}`}>Follow current run</Link>}
            {campaign.data?.last_published && <Link className="btn"
              to={`/r/${campaign.data.last_published}`}>Last published</Link>}
          </div>
          {campaign.data && <CampaignRoadmap key={campaign.data.id} campaign={campaign.data} />}
          {(campaign.error || startCampaign.error || stopCampaign.error) &&
            <div className="err small">{String(campaign.error || startCampaign.error || stopCampaign.error)}</div>}
        </section>
      )}

      <section className="card">
        <div className="card-title">{selfProject ? "Goal and branch base" : "Start a run"}</div>
        {research && <p className="muted">{project?.research_ready ? "Run one experiment against the untouched control. Leave the goal blank to use the project protocol." : "The project operator must install research-round.json before starting an experiment."}</p>}
        <div className="row">
          <input
            className="input"
            aria-label="Run goal" placeholder={research ? "Use the protocol goal" : "Goal for this run"}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !start.isPending && canStart) start.mutate();
            }}
          />
          {project?.worktree === "git" && (
            <select className="input" aria-label="Branch base" value={parentId}
              onChange={(e) => setParentId(e.target.value)}>
              <option value="">{research ? "Protocol starting checkpoint" : "Current Git HEAD"}</option>
              {(runs.data ?? []).filter((r) => research ? r.status === "completed" && r.cost.workflow === "paired-research" : r.status === "merged" && r.cost.published_ref).map((r) =>
                <option key={r.id} value={r.id}>{research ? "Completed round" : "Published run"} {r.id}</option>
              )}
            </select>
          )}
          <button className="btn" disabled={start.isPending || !canStart} onClick={() => start.mutate()}>
            {start.isPending ? "starting…" : "Start one run"}
          </button>
        </div>
        {start.error && <div className="err small">{String(start.error)}</div>}
      </section>

      <section id="run-tree" className="card runs-list">
        <div className="card-title">Run tree</div>
        {runs.error && <div className="err small">{String(runs.error)}</div>}
        <RunTree runs={runs.data ?? []} selected={null} onSelect={(id) => navigate(`/r/${encodeURIComponent(id)}`)} />
        {!runs.isPending && !runs.data?.length && <div className="empty">No runs yet</div>}
      </section>
      </div>}
    </>
  );
}
