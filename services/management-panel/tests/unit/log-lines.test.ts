import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import { escapeHtml, highlightLogText, guessLogLevel } from '../../src/lib/log-lines.ts';

describe('highlightLogText', () => {
  it('escapes log content so it cannot inject markup', () => {
    assert.equal(
      highlightLogText('<script>alert(1)</script>', ''),
      '&lt;script&gt;alert(1)&lt;/script&gt;',
    );
    assert.equal(escapeHtml(`a & "b" <c>`), 'a &amp; &quot;b&quot; &lt;c&gt;');
  });

  it('highlights matches on the escaped text', () => {
    const out = highlightLogText('an ERROR occurred', 'error');
    assert.ok(out.includes('<mark'));
    assert.ok(out.includes('ERROR</mark>'));
  });

  it('a query with markup cannot inject either', () => {
    const out = highlightLogText('plain line', '<img src=x>');
    assert.ok(!out.includes('<img'));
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
