import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { creaturesByWorkloadId } from '../../src/lib/fleet.ts';
import type { CreatureView } from '../../src/components/FleetPet.ts';

function creature(over: Partial<CreatureView> = {}): CreatureView {
  return {
    workload_id: 'c-1',
    display_name: 'web',
    mood: 'content',
    stage: 'adult',
    vitals: { health: 90, energy: 80, hunger: 70, hygiene: 60, morale: 95 },
    retired: false,
    ...over,
  };
}

describe('creaturesByWorkloadId', () => {
  it('indexes creatures by current container id for the app join', () => {
    const byId = creaturesByWorkloadId([
      creature({ workload_id: 'w-1', container_id: 'abc' }),
      creature({ workload_id: 'w-2', container_id: 'def', mood: 'hungry' }),
    ]);
    assert.equal(byId.get('abc')?.workload_id, 'w-1');
    assert.equal(byId.get('def')?.mood, 'hungry');
    assert.equal(byId.get('w-1'), undefined);
    assert.equal(byId.get('missing'), undefined);
  });

  it('falls back to workload id when no container id is present', () => {
    const byId = creaturesByWorkloadId([
      creature({ workload_id: 'abc' }),
      creature({ workload_id: 'def', container_id: null, mood: 'hungry' }),
    ]);
    assert.equal(byId.get('abc')?.display_name, 'web');
    assert.equal(byId.get('def')?.mood, 'hungry');
  });

  it('last creature wins on duplicate container id', () => {
    const byId = creaturesByWorkloadId([
      creature({ workload_id: 'w-1', container_id: 'abc', mood: 'content' }),
      creature({ workload_id: 'w-2', container_id: 'abc', mood: 'sick' }),
    ]);
    assert.equal(byId.get('abc')?.mood, 'sick');
  });

  it('accepts the API explanation trace shape', () => {
    const withExplanation = creature({
      explanation: [
        {
          vital: 'health',
          score: 90,
          signals: { restart_count_24h: 0, healthcheck_ok: true },
        },
      ],
    });
    assert.equal(withExplanation.explanation?.[0].vital, 'health');
    assert.equal(
      creaturesByWorkloadId([withExplanation]).get('c-1')?.explanation
        ?.length,
      1,
    );
  });
});
