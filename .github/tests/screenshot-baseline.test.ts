// SPDX-License-Identifier: AGPL-3.0-or-later
// The screenshot check's baseline: found for the exact base commit, never from a pull request.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const workflows = path.join(__dirname, '../workflows');
const ci = fs.readFileSync(path.join(workflows, 'ci.yml'), 'utf8').replaceAll('\r\n', '\n');
const store = fs.readFileSync(path.join(workflows, 'screenshot_store.yml'), 'utf8').replaceAll('\r\n', '\n');

// The text of the step `name` in `workflow`, up to the next step.
function step(workflow, name) {
  const start = workflow.indexOf(`      - name: ${name}\n`);
  assert.notEqual(start, -1, `Missing workflow step: ${name}`);
  const end = workflow.indexOf('\n      - ', start + 1);
  return workflow.slice(start, end === -1 ? undefined : end);
}

test('the check downloads only the run the script found', () => {
  const wait = step(ci, 'Find the base commit\'s screenshot baseline');
  assert.match(wait, /ankiquest-ci" screenshot-baseline --artifact screenshot-baseline --minutes 30'$/m);
  const download = step(ci, 'Download the screenshot baseline');
  assert.match(download, /run-id: \$\{\{ steps\.baseline\.outputs\.run-id \}\}/);
  assert.match(download, /name: screenshot-baseline\n/);
  assert.doesNotMatch(download, /continue-on-error/);
  const compare = step(ci, 'Compare the screenshots with the baseline');
  assert.match(compare, /ANKIQUEST_SCREENSHOTS_BASELINE/);
  assert.ok(ci.indexOf('Download the screenshot baseline') < ci.indexOf('Compare the screenshots with the baseline'));
});

test('only master pushes and dispatches store a baseline', () => {
  assert.match(store, /on:\n  push:\n    branches:\n      - master\n/);
  assert.doesNotMatch(store, /pull_request/);
  const upload = step(store, 'Upload the baseline');
  assert.match(upload, /name: screenshot-baseline\n/);
  assert.match(upload, /if-no-files-found: error/);
});
