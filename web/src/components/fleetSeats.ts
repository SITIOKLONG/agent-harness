import type { AgentSlot, Ev } from "../types";
import { eventKey, isFleetHandoff, mergeFleetEvents, type FleetInstance } from "./fleetData.ts";

const SHARED = "pool:unassigned";

export type FleetSeat = {
  id: string;
  label: string;
  role?: string;
  kind: "seat" | "recorded" | "stage" | "unknown";
  status?: string;
  node?: string;
  runId?: string;
  groupId: string;
};

export type SeatHandoff = {
  key: string;
  from: FleetSeat;
  to: FleetSeat;
  events: Ev[];
  historical: boolean;
  instance: FleetInstance;
};

export type SeatGroup = {
  key: string;
  instance?: FleetInstance;
  seats: FleetSeat[];
  routes: SeatHandoff[];
};

const text = (value: unknown) => typeof value === "string" && value.trim() ? value : undefined;
const seatKey = (instance: FleetInstance | undefined, seat: string, scoped?: string) =>
  scoped ? JSON.stringify(["seat", instance?.instance_id, scoped])
    : JSON.stringify(["seat", !instance || instance.local ? SHARED : instance.instance_id, seat]);
const orderByName = (a: FleetSeat, b: FleetSeat) => a.label.localeCompare(b.label, undefined, { numeric: true });
const seatOrder = { seat: 0, recorded: 1, stage: 2, unknown: 3 };

/** Seat identity comes only from the pool snapshot or from a persisted *_slot. */
export function fleetSeats(instances: FleetInstance[], sharedSlots: AgentSlot[], history: boolean): SeatGroup[] {
  const shared: SeatGroup = { key: SHARED, seats: [], routes: [] };
  const groups: SeatGroup[] = instances.map((instance) => ({ key: instance.instance_id, instance, seats: [], routes: [] }));
  const byId = new Map<string, FleetSeat>();
  const add = (seat: FleetSeat, group: SeatGroup) => {
    byId.set(seat.id, seat);
    group.seats.push(seat);
    return seat;
  };

  function actual(slot: AgentSlot, group: SeatGroup) {
    if (!text(slot.name)) return;
    const id = seatKey(group.instance, slot.name, slot.seat_id);
    if (byId.has(id)) return;
    add({ id, label: slot.name, role: slot.role, kind: "seat", status: slot.status,
      node: slot.node, runId: slot.run_id ?? undefined, groupId: group.key }, group);
  }

  for (const group of groups) {
    if (group.instance?.status === "online") for (const slot of group.instance.slots ?? []) actual(slot, group);
  }
  for (const slot of sharedSlots) if (!slot.project) actual(slot, shared);

  function endpoint(event: Ev, end: "from" | "to", group: SeatGroup, instance: FleetInstance) {
    const slot = text(event.data[`${end}_slot`]);
    if (slot) {
      const scoped = text(event.data[`${end}_seat_id`]);
      const project = event.project || text(event.data.project);
      const confirmed = scoped && project && scoped === `${encodeURIComponent(project)}/${encodeURIComponent(slot)}`;
      const legacy = !instance.slots?.some(s => s.seat_id);
      const id = confirmed ? seatKey(instance, slot, scoped)
        : legacy ? seatKey(instance, slot) : JSON.stringify(["recorded", group.key, project, slot]);
      const owner = instance.local && legacy ? shared : group;
      return byId.get(id) ?? add({ id, label: slot, kind: "recorded", groupId: owner.key }, owner);
    }
    const stage = text(event.data[`${end}_agent`]);
    const id = JSON.stringify(["stage", group.key, event.run_id, stage ?? [eventKey(event), end]]);
    return byId.get(id) ?? add({
      id, label: stage ?? (end === "from" ? "Unknown sender" : "Unknown recipient"),
      kind: stage ? "stage" : "unknown", groupId: group.key, runId: event.run_id,
    }, group);
  }

  for (const group of groups) {
    const instance = group.instance!;
    if (instance.status !== "online") continue;
    const active = new Set((instance.active_runs ?? []).map(({ id }) => id));
    const routes = new Map<string, SeatHandoff>();
    for (const event of mergeFleetEvents(instance.handoffs ?? []).filter(isFleetHandoff)) {
      const historical = !active.has(event.run_id);
      if (historical && !history) continue;
      const from = endpoint(event, "from", group, instance);
      const to = endpoint(event, "to", group, instance);
      const key = JSON.stringify([group.key, historical, from.id, to.id]);
      const route = routes.get(key) ?? { key, from, to, events: [], historical, instance };
      route.events.push(event);
      routes.set(key, route);
    }
    group.routes = [...routes.values()].sort((a, b) => Number(a.historical) - Number(b.historical));
  }
  if (shared.seats.length) groups.push(shared);
  for (const group of groups) group.seats.sort((a, b) => seatOrder[a.kind] - seatOrder[b.kind] || orderByName(a, b));
  return groups;
}
