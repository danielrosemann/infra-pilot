import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  LOG_REDACTED,
  LogLineBuffer,
  isValidContainerId,
  matchesLogFilter,
  parseLogSubscribe,
  redactLogLine,
} from '../../server/log-stream.ts';

describe('log subscribe validation (#78)', () => {
  it('requires a token and a sane appId', () => {
    assert.deepEqual(parseLogSubscribe({ appId: 'app-1' }), {
      error: 'Authentication required',
    });
    assert.deepEqual(parseLogSubscribe({ token: 't' }), {
      error: 'Missing or invalid appId',
    });
    assert.deepEqual(parseLogSubscribe({ appId: 'a b', token: 't' }), {
      error: 'Missing or invalid appId',
    });
    assert.deepEqual(parseLogSubscribe(null), {
      error: 'Invalid subscribe message',
    });
  });

  it('clamps tail and filter to bounded values', () => {
    const parsed = parseLogSubscribe({
      appId: 'app-1',
      token: 't',
      tail: 99999,
      filter: 'x'.repeat(500),
    });
    assert.ok('request' in parsed);
    assert.equal(parsed.request.tail, 1000);
    assert.equal(parsed.request.filter.length, 200);
    const fallback = parseLogSubscribe({ appId: 'app-1', token: 't', tail: -3 });
    assert.ok('request' in fallback);
    assert.equal(fallback.request.tail, 100);
  });

  it('validates container ids like the docker routes do', () => {
    assert.equal(isValidContainerId('abc123_.-x'), true);
    assert.equal(isValidContainerId('-rf'), false);
    assert.equal(isValidContainerId('a; rm -rf /'), false);
    assert.equal(isValidContainerId(undefined), false);
  });
});

describe('log redaction (#78)', () => {
  it('scrubs assignments, bearer tokens, URL credentials and webhooks', () => {
    const line = redactLogLine(
      'boot token=abc123 password: "hunter2" Authorization: Bearer xyz.123 '
      + 'db=postgres://user:pass@db:5432/app '
      + 'hook=https://discord.com/api/webhooks/1/SECRET',
    );
    assert.ok(!line.includes('abc123'));
    assert.ok(!line.includes('hunter2'));
    assert.ok(!line.includes('xyz.123'));
    assert.ok(!line.includes('user:pass'));
    assert.ok(!line.includes('SECRET'));
    assert.ok(line.includes(LOG_REDACTED));
  });

  it('scrubs JWTs and known token prefixes', () => {
    const line = redactLogLine(
      'jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.signature ghp_1234567890abcdefghij',
    );
    assert.ok(!line.includes('eyJhbGci'));
    assert.ok(!line.includes('ghp_1234'));
  });

  it('leaves benign lines untouched', () => {
    const line = '2026-12-11 INFO worker started, listening on :8080';
    assert.equal(redactLogLine(line), line);
  });
});

describe('log filtering and line buffering (#78)', () => {
  it('matches substrings case-insensitively', () => {
    assert.equal(matchesLogFilter('ERROR disk full', 'error'), true);
    assert.equal(matchesLogFilter('INFO ok', 'error'), false);
    assert.equal(matchesLogFilter('anything', ''), true);
  });

  it('reassembles lines split across chunks and flushes the tail', () => {
    const buffer = new LogLineBuffer();
    assert.deepEqual(buffer.push('first\nsec'), ['first']);
    assert.deepEqual(buffer.push('ond\r\nthird'), ['second']);
    assert.deepEqual(buffer.flush(), ['third']);
    assert.deepEqual(buffer.flush(), []);
  });
});
