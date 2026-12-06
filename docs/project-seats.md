# Project-owned agent seats

Each configured project has a separate seat roster and its own queue for each
agent role. A Builder in one project does not become a different project's
Builder when it rests. The same human label, such as `builder-1`, can appear
on several teams. Use the stable `seat_id` with the fleet instance ID as the
identity of that physical seat. Each invocation still gets its own `agent_id`.

Agent admission takes a project permit and a shared per-role permit for the
API instance. Local rosters do not multiply physical concurrency.
`BUILDER_SLOTS`, `STRATEGIST_SLOTS`, `RED_TEAM_SLOTS` and `LEAD_SLOTS`
are shared limits within an instance. Each project has at most one working
Lead, regardless of the shared Lead limit. The default shared Lead limit is
one. Separately installed API instances keep their own pools and limits.

`GET /api/projects/{project}/agents` returns only that team's seats and
recent invocations. `GET /api/agents?project={project}` is equivalent.
The `capacities` field remains shared, and `project_capacities` is the
selected team's nominal capacity. The fleet feed includes exact Run
ownership for stage and activity. A directed handoff carries short labels
and project-scoped seat IDs. Foreign invocation IDs cannot be used to
link a handoff to another project's seat.

A process restart does not claim that prior agents are still working. The
existing recovery path marks unfinished invocations interrupted. New
invocations use the same deterministic project seat IDs, preserving fleet
and historical data without inheriting a stale agent lease.
