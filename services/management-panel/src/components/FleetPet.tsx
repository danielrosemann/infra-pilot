/**
 * FleetPet (Living Fleet barecode) — renders one creature's mood + stage.
 *
 * Mounted in AppCard.tsx next to the app name. Dashboard.tsx loads the
 * creatures via apiClient.listCreatures() (panel proxy → orchestrator
 * fleet API) and passes the creature whose workload id matches the
 * app's container id. Do NOT fetch the orchestrator directly from the
 * browser.
 */

export type CreatureMood =
  | 'thriving'
  | 'content'
  | 'sleepy'
  | 'hungry'
  | 'sick'
  | 'stressed'
  | 'sad'
  | 'ghost';

export interface CreatureExplanationRow {
  vital: string;
  score: number | null;
  signals: Record<string, unknown>;
}

export interface CreatureView {
  workload_id: string;
  /**
   * Current container instance of the workload (changes on rebuild).
   * The dashboard joins creatures to apps via this id; absent/null for
   * views produced before the identity split.
   */
  container_id?: string | null;
  display_name: string;
  mood: CreatureMood;
  stage: string;
  vitals: Record<string, number | null>;
  retired: boolean;
  /**
   * Per-vital raw-signal trace from the fleet API (`explain()` in
   * living_fleet.py). Absent for views produced without it.
   */
  explanation?: CreatureExplanationRow[];
}

const MOOD_EMOJI: Record<CreatureMood, string> = {
  thriving: '🌟',
  content: '😊',
  sleepy: '😴',
  hungry: '🍽️',
  sick: '🤒',
  stressed: '😰',
  sad: '😢',
  ghost: '👻',
};

export function FleetPet({ creature }: { creature: CreatureView }) {
  const emoji = MOOD_EMOJI[creature.mood] ?? '❓';
  return (
    <span
      role="img"
      className="fleet-pet"
      title={`${creature.display_name} is ${creature.mood} (${creature.stage})`}
      aria-label={`${creature.display_name}, mood ${creature.mood}, stage ${creature.stage}`}
    >
      <span aria-hidden="true">{emoji}</span>
    </span>
  );
}
