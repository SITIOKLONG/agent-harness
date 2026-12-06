// Invoked by the pytest integration smoke with persisted API responses on stdin.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { api } from "../api.ts";
import { aggregateHandoffs } from "../handoffs.ts";

const { urls, expected } = JSON.parse(readFileSync(0, "utf8"));
const projects = Object.keys(expected);
globalThis.fetch = async (url) => {
  assert.ok(Object.hasOwn(urls, url), url);
  return Response.json(urls[url]);
};

function assertOwnHandoff({ project, events }) {
  const { project: owner, run, id, message, ...endpoints } = expected[project];
  assert.equal(project, owner);
  const edges = aggregateHandoffs(events);
  assert.equal(edges.length, 1);
  const [edge] = edges;
  assert.equal(edge.latest.id, id, `${project} latest event ID`);
  assert.equal(edge.count, 1);
  assert.equal(events.length, 1);
  assert.equal(edge.latest.run_id, run);
  assert.equal(edge.latest.message, message);
  for (const [key, value] of Object.entries(endpoints)) {
    assert.equal(edge.latest.data[key], value, `event ${id} ${key}`);
  }
}

const correct = await api.allProjectHandoffs(projects);
for (const bucket of correct) {
  assertOwnHandoff(bucket);
  assert.deepEqual(bucket.mismatches ?? [], []);
}

const [alpha, beta] = projects;
const foreign = urls[`/api/runs/${beta}/handoffs`][0];
urls[`/api/runs/${alpha}/handoffs`].push(foreign, { ...foreign, kind: "message", id: -1 });
const mixed = await api.allProjectHandoffs(projects);
mixed.forEach(assertOwnHandoff);
assert.deepEqual(mixed[0].mismatches, [{
  eventId: foreign.id, expectedRun: alpha, eventRun: beta, lineageProject: alpha,
}]);
assert.deepEqual(mixed[1].mismatches, []);
console.log(`Checked persisted events ${expected[alpha].id} (${alpha}) and ${foreign.id} (${beta})`);
