import { useQuery } from "@tanstack/react-query";
import { Link, useParams } from "react-router-dom";
import { FleetGraph } from "../components/FleetGraph";
import { readFleet } from "../components/fleetData";
import { remoteBase, runGoal } from "../components/portfolioData";

export default function RemoteTeam() {
  const { instance = "", profile = "" } = useParams();
  const fleet = useQuery({ queryKey: ["fleet-registry"], queryFn: readFleet, refetchInterval: 4000 });
  const owner = fleet.data?.instances.find(row => row.instance_id === instance);
  const project = owner?.projects?.find(row => row.name === profile);
  const name = owner?.project_aliases?.[profile] || profile;
  const base = owner && remoteBase(owner.dashboard_url);
  const slots = (owner?.slots ?? []).filter(slot => slot.project === profile);
  const runs = project?.active_runs ?? [];
  const handoffs = (owner?.handoffs ?? []).filter(event => event.project === profile);
  const status = fleet.isError ? "Fleet connection interrupted." : fleet.isPending ? "Connecting to installation…"
    : owner?.status !== "online" ? "Installation unavailable." : !project ? "Project unavailable on this installation."
    : !project.enabled ? "Project disabled." : runs.length ? "Project team is active." : "Project team is idle.";
  return <div className="fleet-page">
    <section className="hero small"><div><Link className="link" to="/">Project dashboard</Link>
      <h1>{name}</h1><p>{project?.description}</p></div>
      {base && project && <a className="link" href={new URL(`p/${encodeURIComponent(profile)}#work`, base).href}>Open project controls ↗</a>}
    </section>
    {runs[0] && <p className="project-current-work">Current work · {runGoal(runs[0].goal)}</p>}
    <FleetGraph title="Fleet topology" sectionId="fleet-topology" status={status} showOrder={false}
      instances={!owner || !project || fleet.isError ? [] : [{ ...owner, label: name, status: project.enabled ? "online" : "disabled",
        active_runs: runs, slots, handoffs }]} />
  </div>;
}
