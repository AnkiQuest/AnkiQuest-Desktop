// SPDX-License-Identifier: AGPL-3.0-or-later
// A skipped job counts as a successful required check. Only a successful
// change detection that explicitly reports false may skip the build checks.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const ci = fs.readFileSync(path.join(__dirname, '../workflows/ci.yml'), 'utf8').replaceAll('\r\n', '\n');

function job(id: string): string {
  const match = ci.match(new RegExp('^  ' + id + ':\\n((?: {4}[^\\n]*\\n|\\n)*)', 'm'));
  assert.ok(match, `missing job ${id}`);
  return match[1];
}

// Evaluate just the status and comparison expressions these job gates use.
// An unrecognised atom fails the test rather than executing workflow text.
function runs(id: string, result: string, code: string, cancelled = false, screenshots = 'success'): boolean {
  const match = job(id).match(/^ {4}if: (.+)$/m);
  assert.ok(match, `missing ${id} condition`);
  let expr = match[1].replace(/^\$\{\{\s*|\s*\}\}$/g, '');
  // GitHub adds success() implicitly absent a status function.
  const explicitStatus = expr.includes('!cancelled()');
  const success = !cancelled && result === 'success' && (id !== 'banner' || screenshots === 'success');
  const atoms: [string, boolean][] = [
    ['!cancelled()', !cancelled],
    ["needs.changes.result != 'success'", result !== 'success'],
    ["needs.changes.outputs.code != 'false'", code !== 'false'],
    ["needs.changes.outputs.code == 'true'", code === 'true'],
    ["needs.screenshots.result != 'skipped'", screenshots !== 'skipped'],
  ];
  for (const [atom, value] of atoms) {
    expr = expr.replaceAll(atom, String(value));
  }
  assert.match(expr, /^(?:true|false|[&|()\s])+$/, `unexpected condition for ${id}`);
  // The allowlist above leaves only boolean literals and operators.
  return (explicitStatus || success) && new Function(`return (${expr})`)();
}

const jobs = ['desktop-compat', 'desktop', 'screenshots', 'workflow-tests', 'addon-package', 'banner'];
for (const id of jobs) {
  test(`${id} skips only after successful docs-only detection`, () => {
    assert.equal(runs(id, 'success', 'false'), false, 'confirmed docs-only');
    assert.equal(runs(id, 'success', 'true'), true, 'changes require checks');
    assert.equal(runs(id, 'success', ''), true, 'missing output is not docs-only');
    for (const result of ['failure', 'skipped', 'cancelled', '']) {
      for (const code of ['', 'false', 'true']) {
        assert.equal(runs(id, result, code), true, `${result} / ${code} must run on an active workflow`);
      }
    }
    for (const result of ['success', 'failure', 'skipped', 'cancelled', '']) {
      assert.equal(runs(id, result, 'true', true), false, 'workflow cancellation stops new work');
    }
  });
}

test('the ruleset-facing job names and banner dependency stay unchanged', () => {
  for (const [id, name] of [
    ['desktop-compat', 'Desktop (Anki 24.11)'],
    ['desktop', 'Desktop (Anki 26.9.4)'],
    ['addon-package', 'Add-on archive'],
  ]) {
    assert.ok(job(id).includes(`    name: ${name}\n    needs: changes\n`));
  }
  assert.match(job('banner'), /^ {4}needs: \[changes, screenshots\]$/m);
  assert.equal(runs('banner', 'failure', '', false, 'skipped'), false, 'no screenshot job');
  assert.equal(runs('banner', 'failure', '', false, 'failure'), true, 'banner follows the new drawing');
});
