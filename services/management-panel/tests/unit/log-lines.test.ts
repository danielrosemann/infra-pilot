import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { splitHighlight, guessLogLevel } from '../../src/lib/log-lines.ts';

describe('splitHighlight', () => {
  it('returns the whole line as one segment without a query', () => {
    assert.deepEqual(splitHighlight('<script>alert(1)</script>', ''), [
      { text: '<script>alert(1)</script>', match: false },
    ]);
  });

  it('marks case-insensitive matches', () => {
    assert.deepEqual(splitHighlight('an ERROR occurred, error again', 'error'), [
      { text: 'an ', match: false },
      { text: 'ERROR', match: true },
      { text: ' occurred, ', match: false },
      { text: 'error', match: true },
      { text: ' again', match: false },
    ]);
  });

  it('treats the query as literal text, not a regex', () => {
    assert.deepEqual(splitHighlight('a.c and abc', 'a.c'), [
      { text: 'a.c', match: true },
      { text: ' and abc', match: false },
    ]);
  });

  it('no match keeps the line intact', () => {
    assert.deepEqual(splitHighlight('plain line', '<img src=x>'), [
      { text: 'plain line', match: false },
    ]);
  });
});

describe('guessLogLevel', () => {
  it('classifies by content, stderr is at least WARN', () => {
    assert.equal(guessLogLevel('ERROR: boom'), 'ERROR');
    assert.equal(guessLogLevel('warning: slow'), 'WARN');
    assert.equal(guessLogLevel('debug output'), 'DEBUG');
    assert.equal(guessLogLevel('all good'), 'INFO');
    assert.equal(guessLogLevel('all good', 'stderr'), 'WARN');
    assert.equal(guessLogLevel('fatal crash', 'stderr'), 'ERROR');
  });
});
