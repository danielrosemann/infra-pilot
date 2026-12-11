/**
 * Pure helpers for rendering streamed log lines (idea #78).
 * Kept out of the component so escaping/highlighting is unit-testable:
 * log content is untrusted and must never reach the DOM as raw HTML.
 */

export type LogLevel = 'INFO' | 'WARN' | 'ERROR' | 'DEBUG';

export function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/**
 * Escape the message, then wrap case-insensitive matches of the query
 * in <mark>. Both sides are escaped before matching, so neither the
 * log line nor the query can inject markup.
 */
export function highlightLogText(text: string, query: string): string {
  const escapedText = escapeHtml(text);
  if (!query) return escapedText;
  const escapedQuery = escapeHtml(query).replace(
    /[.*+?^${}()|[\]\\]/g,
    '\\$&',
  );
  const parts = escapedText.split(new RegExp(`(${escapedQuery})`, 'gi'));
  return parts
    .map((part) =>
      part.toLowerCase() === escapeHtml(query).toLowerCase()
        ? `<mark class="bg-yellow-500/30 text-yellow-200 rounded px-0.5">${part}</mark>`
        : part,
    )
    .join('');
}

/** Best-effort level from line content; stderr lines are at least WARN. */
export function guessLogLevel(line: string, stream?: string): LogLevel {
  if (/\b(error|fatal|panic|exception|traceback)\b/i.test(line)) return 'ERROR';
  if (/\b(warn|warning|deprecated)\b/i.test(line)) return 'WARN';
  if (/\bdebug\b/i.test(line)) return 'DEBUG';
  return stream === 'stderr' ? 'WARN' : 'INFO';
}
