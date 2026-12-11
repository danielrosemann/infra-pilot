/**
 * Log streaming helpers (idea #78, lightsaber-log-tailing).
 *
 * The WebSocket log stream used to spawn `docker logs -f <whatever the
 * client sent>` with no authentication, no ownership check, stdout only,
 * and no protection against secrets printed by the container. The pure
 * pieces live here so they can be unit-tested without a socket or Docker:
 * subscribe-request validation, secret redaction, substring filtering and
 * chunk-to-line buffering. `index.ts` owns auth, ownership and spawning.
 */

export const LOG_REDACTED = '[redacted]';
export const LOG_TAIL_DEFAULT = 100;
export const LOG_TAIL_MAX = 1000;
export const LOG_FILTER_MAX = 200;

export interface LogSubscribeRequest {
  appId: string;
  token: string;
  tail: number;
  filter: string;
}

const CONTAINER_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/;

/** Same container-id shape the docker action routes already enforce. */
export function isValidContainerId(value: unknown): value is string {
  return typeof value === 'string' && CONTAINER_ID_PATTERN.test(value);
}

/**
 * Validate a `{type:'subscribe'|'subscribe:metrics', ...}` message.
 * The token travels in the first message, never in the socket URL, so it
 * does not end up in proxy/access logs. Returns an error string instead
 * of throwing so the socket handler can report it to the client.
 */
export function parseLogSubscribe(
  msg: unknown,
): { request: LogSubscribeRequest } | { error: string } {
  if (!msg || typeof msg !== 'object') return { error: 'Invalid subscribe message' };
  const m = msg as Record<string, unknown>;
  const appId = typeof m.appId === 'string' ? m.appId.trim() : '';
  if (!appId || appId.length > 128 || /[\s\u0000-\u001f]/.test(appId)) {
    return { error: 'Missing or invalid appId' };
  }
  const token = typeof m.token === 'string' ? m.token : '';
  if (!token) return { error: 'Authentication required' };
  const rawTail = Number(m.tail);
  const tail = Number.isFinite(rawTail) && rawTail > 0
    ? Math.min(Math.floor(rawTail), LOG_TAIL_MAX)
    : LOG_TAIL_DEFAULT;
  const filter = typeof m.filter === 'string'
    ? m.filter.slice(0, LOG_FILTER_MAX)
    : '';
  return { request: { appId, token, tail, filter } };
}

const SENSITIVE_ASSIGNMENT =
  /\b(token|secret|password|passwd|api[_-]?key|authorization|credential|private[_-]?key)\b(\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;]+)/gi;
const BEARER_TOKEN = /\bBearer\s+[A-Za-z0-9._~+/=-]+/g;
const URL_CREDENTIALS = /(\b[a-z][a-z0-9+.-]*:\/\/)[^\s/@:]+:[^\s/@]+@/gi;
const SECRET_WEBHOOK_URL =
  /https:\/\/(?:discord\.com|hooks\.slack\.com)\/[^\s"']+/gi;
const JWT = /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g;
const KNOWN_TOKEN_PREFIX =
  /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b|\bsk-[A-Za-z0-9]{20,}\b/g;

/**
 * Scrub secrets a container may print before a log line leaves the server.
 * Deliberately conservative: benign lines pass through untouched.
 */
export function redactLogLine(line: string): string {
  return line
    .replace(SECRET_WEBHOOK_URL, LOG_REDACTED)
    .replace(URL_CREDENTIALS, `$1${LOG_REDACTED}@`)
    .replace(BEARER_TOKEN, `Bearer ${LOG_REDACTED}`)
    .replace(SENSITIVE_ASSIGNMENT, `$1$2${LOG_REDACTED}`)
    .replace(JWT, LOG_REDACTED)
    .replace(KNOWN_TOKEN_PREFIX, LOG_REDACTED);
}

/** Case-insensitive substring filter; empty filter matches everything. */
export function matchesLogFilter(line: string, filter: string): boolean {
  if (!filter) return true;
  return line.toLowerCase().includes(filter.toLowerCase());
}

/**
 * Docker delivers arbitrary chunks, not lines. Buffer per stream so the
 * client (and the filter/redactor) always sees whole lines; a final
 * partial line is emitted on flush() when the process ends.
 */
export class LogLineBuffer {
  private pending = '';

  push(chunk: string): string[] {
    this.pending += chunk;
    const parts = this.pending.split('\n');
    this.pending = parts.pop() ?? '';
    return parts.map((line) => line.replace(/\r$/, ''));
  }

  flush(): string[] {
    if (!this.pending) return [];
    const line = this.pending.replace(/\r$/, '');
    this.pending = '';
    return [line];
  }
}
