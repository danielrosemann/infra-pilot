/**
 * Pure helpers for rendering streamed log lines (idea #78).
 * Kept out of the component so highlighting is unit-testable: log
 * content is untrusted, so matches are returned as plain segments
 * for React to render as text nodes — never as raw HTML.
 */

export type LogLevel = 'INFO' | 'WARN' | 'ERROR' | 'DEBUG';

export interface HighlightSegment {
  text: string;
  match: boolean;
}

/**
 * Split a log line into segments, marking case-insensitive matches
 * of the query. The caller renders segments as text (matches wrapped
 * in <mark>), so neither the line nor the query can inject markup.
 */
export function splitHighlight(text: string, query: string): HighlightSegment[] {
  if (!query) return [{ text, match: false }];
  const haystack = text.toLowerCase();
  const needle = query.toLowerCase();
  const segments: HighlightSegment[] = [];
  let pos = 0;
  for (;;) {
    const idx = haystack.indexOf(needle, pos);
    if (idx === -1) break;
    if (idx > pos) segments.push({ text: text.slice(pos, idx), match: false });
    segments.push({ text: text.slice(idx, idx + query.length), match: true });
    pos = idx + query.length;
  }
  if (pos < text.length) segments.push({ text: text.slice(pos), match: false });
  return segments;
}

/** Best-effort level from line content; stderr lines are at least WARN. */
export function guessLogLevel(line: string, stream?: string): LogLevel {
  if (/\b(error|fatal|panic|exception|traceback)\b/i.test(line)) return 'ERROR';
  if (/\b(warn|warning|deprecated)\b/i.test(line)) return 'WARN';
  if (/\bdebug\b/i.test(line)) return 'DEBUG';
  return stream === 'stderr' ? 'WARN' : 'INFO';
}
