import type { CreatureView } from '../components/FleetPet';

/**
 * Index creatures by current container id so the dashboard can join
 * them to apps via `app.container_id`. The creature itself is keyed
 * by the stable workload id (see fleet_collect.py) and survives
 * rebuilds; only its container instance changes. Views without a
 * container id (older orchestrator) fall back to the workload id,
 * which used to be the container id.
 */
export function creaturesByWorkloadId(
  creatures: CreatureView[],
): Map<string, CreatureView> {
  const byId = new Map<string, CreatureView>();
  for (const creature of creatures) {
    byId.set(creature.container_id ?? creature.workload_id, creature);
  }
  return byId;
}
