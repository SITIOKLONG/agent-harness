import { useQueries, useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { FleetGraph } from "../components/FleetGraph";
import { ACTIVE, eventKey, eventTime, formatClock, isFleetHandoff, localInstances, mergeFleetEvents, readFleet, runUrl, short } from "../components/fleetData";
import { policyEvent, policyName, policyRole } from "../components/policyData";
import { useEventStream } from "../hooks";
import "../components/fleet.css";

export default function Overview() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats, refetchInterval: 7000 });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const runs = useQuery({ queryKey: ["runs"], queryFn: () => api.runs(), refetchInterval: 5000 });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 3000 });
  const fleet = useQuery({ queryKey: ["fleet-registry"], queryFn: readFleet, refetchInterval: 5000, retry: 1 });
  const local = fleet.data?.configured === false;
  const { events, connected } = useEventStream();
  const listed = runs.data ?? [];
  const localActive = listed.filter(({ status }) => ACTIVE.has(status));
  const traffic = useQueries({
    queries: [...localActive, ...listed.filter(({ status }) => !ACTIVE.has(status))].slice(0, 12).map(({ id }) => ({
      queryKey: ["handoffs", id], queryFn: () => api.handoffs(id), enabled: local,
      refetchInterval: localActive.some((run) => run.id === id) ? 6000 : false,
      retry: 1,
    })),
  });
  const history = useQuery({
    queryKey: ["events"], queryFn: () => api.events(undefined, 160), enabled: local, refetchInterval: 15000,
  });
  const localEvents = mergeFleetEvents([...(history.data ?? []), ...traffic.flatMap(({ data }) => data ?? []), ...events]);
  const slots = agents.data?.slots ?? [];
  const instances = local ? localInstances(projects.data ?? [], listed, slots, localEvents) : fleet.data?.instances ?? [];
  const online = instances.filter(({ status }) => status === "online");
  const active = online.flatMap(({ slots, active_runs }) => {
    const ids = new Set((active_runs ?? []).map((run) => run.id));
    return (slots ?? []).filter((slot) => slot.status === "working" && slot.run_id && ids.has(slot.run_id));
  });
  const activeRuns = online.reduce((sum, row) => sum + (row.active_runs?.length ?? 0), 0);
  const scopedHandoffs = online.flatMap((instance) =>
    mergeFleetEvents(instance.handoffs ?? []).filter(isFleetHandoff).map((event) => ({ event, instance })),
  ).sort((a, b) => eventTime(b.event.ts) - eventTime(a.event.ts) || (b.event.id ?? 0) - (a.event.id ?? 0));
  const checked = online.flatMap((instance) => mergeFleetEvents(instance.activity ?? [])
    .filter((event) => event.kind === "metric" && event.role === "verifier" && typeof event.data.passed === "boolean")
    .map((event) => ({ event, instance })))
    .sort((left, right) => eventTime(right.event.ts) - eventTime(left.event.ts)).slice(0, 9);
  const policyDecisions = online.flatMap((instance) => mergeFleetEvents(instance.activity ?? []).flatMap((event) => {
    const policy = policyEvent(event);
    return policy ? [{ event, instance, policy }] : [];
  })).sort((a, b) => eventTime(b.event.ts) - eventTime(a.event.ts) || (b.event.id ?? 0) - (a.event.id ?? 0))
    .slice(0, 6);
  const freshness = fleet.dataUpdatedAt ? formatClock(new Date(fleet.dataUpdatedAt).toISOString()) : null;
  const status = fleet.isError ? "Registry reconnecting" : fleet.isPending ? "Connecting" :
    local ? connected ? "Live" : "Stream reconnecting" : "Polling registry";
  const canvasStatus = fleet.isError ? "Registry unavailable. Any retained snapshot is not live." :
    fleet.isPending ? "Reading the Fleet registry…" :
    !instances.length ? "No registered installations or enabled local profiles." :
    local ? "Local profiles · one shared execution pool. Only activity with a known project is shown here." : undefined;

  return (
    <div className="fleet-page">
      <header className="fleet-page-header">
        <div>
          <div className="fleet-kicker">Operations / fleet</div>
          <h1>Live fleet viewer</h1>
          <p>Follow the agents doing the work, the checks deciding what counts, and the messages between them.</p>
        </div>
        <div className="fleet-live-note">
          <span data-live={!fleet.isError && (local ? connected : !fleet.isPending)} /> {status}
          {freshness && <small>Registry checked at {freshness}</small>}
        </div>
      </header>

      <dl className="fleet-counters">
        <div><dd>{active.length}</dd><dt>Seats working now</dt></div>
        <div><dd>{activeRuns}</dd><dt>Active runs</dt></div>
        <div><dd>{scopedHandoffs.length}</dd><dt>Recorded handoffs in view</dt></div>
        <div><dd>{online.length} / {instances.length}</dd><dt>{local ? "Local profiles online" : "Installations online"}</dt></div>
        <div><dd>{stats.data?.merged ?? "—"}</dd><dt>Local published runs</dt></div>
      </dl>

      <FleetGraph instances={instances} status={canvasStatus} sharedIdle={local ? slots : undefined} />

      <div className="fleet-overview-columns fleet-observation">
      <section className="fleet-section" aria-labelledby="fleet-hub">
        <div className="fleet-section-heading">
          <div><div className="fleet-kicker">Coordination record</div><h2 id="fleet-hub">Inside the hub</h2></div>
          <span className="fleet-section-note">Recorded messages between agents</span>
        </div>
        {scopedHandoffs.length ? (
          <ol className="fleet-hub-list">
            {scopedHandoffs.slice(0, 12).map(({ event, instance }) => (
              <li key={JSON.stringify([instance.instance_id, eventKey(event)])}>
                <div className="fleet-hub-meta">
                  <span>{instance.label || instance.instance_id}</span>
                  <time dateTime={event.ts}>{formatClock(event.ts)}</time>
                </div>
                <div>
                  <strong>{String(event.data.from_agent)} <span aria-hidden="true">→</span> {String(event.data.to_agent)}</strong>
                  <p>{short(event.message, 220) || "(No message text)"}</p>
                </div>
                <a href={`${runUrl(instance, event.run_id) ?? ""}#handoffs`}>Open run ↗</a>
              </li>
            ))}
          </ol>
        ) : <p className="fleet-empty">No handoffs have been recorded in this view.</p>}
      </section>

      <section className="fleet-section" aria-labelledby="fleet-checks">
        <div className="fleet-section-heading">
          <div><div className="fleet-kicker">Verification record</div><h2 id="fleet-checks">Checker runs</h2></div>
          <span className="fleet-section-note">Latest results</span>
        </div>
        {checked.length ? <ul className="fleet-check-list">
          {checked.map(({ event, instance }) => <li key={JSON.stringify([instance.instance_id, eventKey(event)])}>
            <a href={runUrl(instance, event.run_id)}>{short(event.node || "Check", 22)}</a>
            <time dateTime={event.ts}>{formatClock(event.ts)}</time>
            <span data-pass={event.data.passed === true}>{event.data.passed ? "passed" : "failed"}</span>
          </li>)}
        </ul> : <p className="fleet-empty">No recent checker results in this view.</p>}
      </section>
      </div>
      {!!policyDecisions.length && <section className="fleet-section fleet-policy-section" aria-labelledby="fleet-policies">
        <div className="fleet-section-heading">
          <div><div className="fleet-kicker">Learning record</div><h2 id="fleet-policies">Policy decisions</h2></div>
          <span className="fleet-section-note">Recorded states at decision time</span>
        </div>
        <ol className="fleet-hub-list">
          {policyDecisions.map(({ event, instance, policy }) => {
            const href = runUrl(instance, event.run_id);
            return <li key={JSON.stringify([instance.instance_id, eventKey(event)])}>
              <div className="fleet-hub-meta">
                <span>{instance.label || instance.instance_id}</span>
                <time dateTime={event.ts}>{formatClock(event.ts)}</time>
              </div>
              <div>
                <strong>{policyRole(policy.role)} · {policy.status === "trial" ? "Trial, not promoted" : policy.status.replace(/_/g, " ")}</strong>
                <p>{policyName(policy.rule)}</p>
              </div>
              {href && <a href={`${href}#policy-evidence`}>Open evidence ↗</a>}
            </li>;
          })}
        </ol>
      </section>}
      <div className="fleet-overview-columns">
        <section className="fleet-section" aria-labelledby="fleet-projects">
          <div className="fleet-section-heading"><div><div className="fleet-kicker">This server</div>
            <h2 id="fleet-projects">Projects</h2></div></div>
          {(projects.data ?? []).map((project) => (
            <Link className="fleet-project-row" key={project.name} to={`/p/${encodeURIComponent(project.name)}`}>
              <div><strong>{project.name}</strong><p>{project.description || "No description"}</p></div>
              <span>{project.enabled ? "Enabled" : "Disabled"} ↗</span>
            </Link>
          ))}
          {!projects.data?.length && <p className="fleet-empty">No local projects to show.</p>}
        </section>
        <section className="fleet-section" aria-labelledby="fleet-runs">
          <div className="fleet-section-heading"><div><div className="fleet-kicker">Execution records</div>
            <h2 id="fleet-runs">Recent local runs</h2></div></div>
          {listed.slice(0, 8).map((run) => (
            <Link className="fleet-project-row" key={run.id} to={`/r/${encodeURIComponent(run.id)}`}>
              <div><strong>{run.project}</strong><p>{short(run.goal, 72) || run.id}</p></div>
              <span>{run.status.replace(/_/g, " ")} ↗</span>
            </Link>
          ))}
          {!listed.length && <p className="fleet-empty">No local run records.</p>}
        </section>
      </div>
    </div>
  );
}
