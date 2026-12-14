// The build-verification script is the thing that would have caught three
// deploys in a row shipping a bundle without the Students-page number column.
// It is only worth having if it actually fails — so these tests run it against
// hand-made bundles and assert the exit code, not the log text.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// Jest runs this file through babel as CommonJS, so `import.meta` is unavailable.
// The script under test is invoked as a child process, and the repo root is what
// matters, not this file's own URL.
const script = join(process.cwd(), 'scripts', 'verify-build.mjs');

// Every string the checker looks for, so a "complete" fixture can satisfy all of them.
const FULL_BUNDLE = `
  var a = "Phone not recorded";
  var b = "cohort-";
  var c = "Finished";
  var d = "Submissions";
`;

let dir;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), 'verify-build-'));
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

const writeBundle = (body, name = 'main.abc123.js') => {
  mkdirSync(join(dir, 'static', 'js'), { recursive: true });
  writeFileSync(join(dir, 'static', 'js', name), body);
};

const run = () => {
  try {
    execFileSync('node', [script, dir], { stdio: 'pipe' });
    return 0;
  } catch (err) {
    return err.status ?? 1;
  }
};

test('passes when every shipped feature is in the bundle', () => {
  writeBundle(FULL_BUNDLE);
  expect(run()).toBe(0);
});

test('fails when the contact-number column is missing', () => {
  // exactly the bundle that shipped three times: everything else present,
  // the phone line absent
  writeBundle(FULL_BUNDLE.replace('var a = "Phone not recorded";', 'var a = "";'));
  expect(run()).toBe(1);
});

test('fails when the batch x group matrix is missing', () => {
  writeBundle(FULL_BUNDLE.replace('var b = "cohort-";', 'var b = "";'));
  expect(run()).toBe(1);
});

test('fails when the finished-tests section is missing', () => {
  writeBundle(FULL_BUNDLE.replace('var c = "Finished";', 'var c = "";'));
  expect(run()).toBe(1);
});

test('fails loudly when there is no build at all', () => {
  // nothing written: the directory exists but holds no .js
  expect(run()).toBe(2);
});

test('reads every emitted chunk, not just the main bundle', () => {
  // feature text lives in a lazily-loaded chunk; a checker that only looked at
  // main.js would wrongly fail the build
  writeBundle('var x = "Submissions";', 'main.abc123.js');
  writeBundle('var a = "Phone not recorded"; var b = "cohort-"; var c = "Finished";', '239.def456.chunk.js');
  expect(run()).toBe(0);
});
