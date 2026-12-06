import assert from "node:assert/strict";
import { localInstances } from "../components/fleetData.ts";
import { fleetSeats } from "../components/fleetSeats.ts";

globalThis.window = { location: { origin: "http://127.0.0.1:8000" } };
const run = (id, project, status = "running") => ({ id, project, status, goal: id });
const slot = (name, role, run_id = null) => ({
  name, role, run_id, status: run_id ? "working" : "resting", node: "build", since: null,
});
const handoff = (id, run_id, from_agent, to_agent, from_slot = null, to_slot = null) => ({
  id, run_id, kind: "handoff", node: from_agent, role: "orchestrator", ts: "2026-01-01T12:00:00Z",
  data: { from_agent, to_agent, from_slot, to_slot }, message: `record ${id}`,
});
const actual = [
  slot("strategist-1", "strategist", "alpha-active"), slot("strategist-2", "strategist", "alpha-active"),
  slot("builder-1", "builder", "alpha-active"), slot("builder-2", "builder", "alpha-active"),
  slot("builder-3", "builder", "beta-active"), slot("red_team-1", "red_team"), slot("red_team-2", "red_team"),
];
const events = [
  handoff(1, "alpha-active", "strategy", "build-fast", "strategist-1", "builder-1"),
  handoff(2, "alpha-active", "strategy", "build-slow", "strategist-2", "builder-2"),
  handoff(3, "alpha-active", "strategist-1", "build#0.0"), // Lookalike label is not proof of seat.
  handoff(4, "alpha-active", "strategist-1", "build#0.1"),
  handoff(5, "alpha-active", "", "", null, null),
  handoff(6, "alpha-old", "strategy", "build-fast", "strategist-1", "builder-1"),
  handoff(7, "beta-active", "desk", "build", null, "builder-3"),
  handoff(8, "unowned", "desk", "ignored", "strategist-1", "builder-2"),
];
const profiles = ["alpha", "beta", "disabled"].map((name) => ({ name, enabled: name !== "disabled" }));
const instances = localInstances(profiles, [
  run("alpha-active", "alpha"), run("beta-active", "beta"), run("alpha-old", "alpha", "merged"),
], actual, events);
const [alpha, beta, shared] = fleetSeats(instances, actual, false);
assert.deepEqual([alpha.key, beta.key, shared.key], ["local:alpha", "local:beta", "pool:unassigned"]);
assert.deepEqual(alpha.seats.filter(({ kind }) => kind === "seat").map(({ label }) => label),
  ["builder-1", "builder-2", "strategist-1", "strategist-2"]);
assert.deepEqual(beta.seats.filter(({ kind }) => kind === "seat").map(({ label }) => label), ["builder-3"]);
assert.deepEqual(shared.seats.map(({ label }) => label), ["red_team-1", "red_team-2"]);
assert.equal(new Set([alpha, beta, shared].flatMap(({ seats }) => seats.map(({ id }) => id))).size,
  [alpha, beta, shared].reduce((n, { seats }) => n + seats.length, 0));
const byRecord = (group, id) => group.routes.find(({ events }) => events.some((e) => e.id === id));
const path = (route) => [route.from, route.to].map(({ kind, label }) => [kind, label]);
assert.deepEqual(path(byRecord(alpha, 1)), [["seat", "strategist-1"], ["seat", "builder-1"]]);
assert.deepEqual(path(byRecord(alpha, 2)), [["seat", "strategist-2"], ["seat", "builder-2"]]);
assert.deepEqual(path(byRecord(alpha, 3)), [["stage", "strategist-1"], ["stage", "build#0.0"]]);
assert.notEqual(byRecord(alpha, 3).to.id, byRecord(alpha, 4).to.id);
assert.deepEqual(path(byRecord(alpha, 5)), [["unknown", "Unknown sender"], ["unknown", "Unknown recipient"]]);
assert.equal(byRecord(alpha, 6), undefined);
assert.equal(byRecord(alpha, 7), undefined);
assert.equal(byRecord(alpha, 8), undefined);
assert.equal(byRecord(beta, 1), undefined);
assert.equal(byRecord(fleetSeats(instances, actual, true)[0], 6).historical, true);

// Independently installed pools can reuse a name and even the same run ID.
const installed = ["first", "second"].map((instance_id) => ({
  instance_id, status: "online",
  slots: [slot("builder-1", "builder", "same")],
  active_runs: [{ id: "same" }], handoffs: [handoff(9, "same", "build", "verify", "builder-1", "current_worker")],
}));
const [first, second] = fleetSeats(installed, [], false);
assert.notEqual(first.routes[0].from.id, second.routes[0].from.id);
assert.equal(first.routes[0].to.kind, "recorded");
assert.equal(first.routes[0].to.status, undefined);
assert.equal(second.routes[0].to.groupId, "second");
assert.deepEqual(fleetSeats([{ ...installed[0], status: "offline" }], [], true)[0].seats, []);
console.log("Individual simultaneous seats, missing metadata, project/installation scope, idle slots, and history passed.");

const owners = ["local-one", "local-two"];
const scopedSlots = owners.map(project => ({ ...slot("lead-1", "lead"), project, seat_id: project + "/lead-1" }));
const teams = localInstances(owners.map(name => ({ name, enabled: true })), [], scopedSlots, []);
const ownedGroups = fleetSeats(teams, scopedSlots, false);
assert.equal(ownedGroups.length, 2);
assert.notEqual(ownedGroups[0].seats[0].id, ownedGroups[1].seats[0].id);
assert.deepEqual(ownedGroups.map(g => g.seats[0].groupId), owners.map(p => "local:" + p));
