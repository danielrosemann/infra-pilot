import type { CreatureView } from '../components/FleetPet';

/**
 * Index creatures by workload id so the dashboard can join them to apps.
 * The orchestrator keys creatures by container id (see
 * fleet_collect.py: living_fleet.refresh(container_id, ...)), so apps
 * join via `container_id`, not the panel's DB row id.
 */
export function creaturesByWorkloadId(
  creatures: CreatureView[],
): Map<string, CreatureView> {
  const byId = new Map<string, CreatureView>();
  for (const creature of creatures) {
    byId.set(creature.workload_id, creature);
  }
  return byId;
}
