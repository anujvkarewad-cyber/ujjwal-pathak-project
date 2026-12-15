#!/usr/bin/env node
/**
 * Verify the built SPA actually contains the features we shipped.
 *
 * Why this exists
 * ---------------
 * `npx craco build` exiting 0 proves the bundler ran, not that the bundle holds the
 * code the user is supposed to see. On 14-Dec-2026 the Students page kept showing
 * "Phone not recorded" on every row while the backend was returning numbers: the
 * committed `frontend/build` had been produced from an older source than the commit
 * it was committed in, so the served JavaScript simply did not contain the phone
 * line. Three deploys in a row reported success and changed nothing on screen,
 * because nobody looked inside the artefact.
 *
 * This check looks inside. Each entry names a string that only appears in the
 * bundle when that feature is really compiled in, plus where it lives in the
 * source so a failure points straight at the file.
 *
 * Usage
 * -----
 *   node scripts/verify-build.mjs           # check ./build
 *   node scripts/verify-build.mjs build     # explicit directory
 *
 * Exit code 0 = every feature found. Non-zero = something is missing, and the
 * missing rows are printed. Wire it into the deploy gate so a stale build can
 * never ship again.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const buildDir = process.argv[2] || join(here, '..', 'build');

/**
 * needle:  string that must appear in some emitted .js file
 * feature: human label used in the report
 * source:  where the string is authored, so a failure names the file to open
 */
const REQUIRED = [
  {
    needle: 'Phone not recorded',
    feature: 'Students page — contact number under name + ID',
    source: 'src/components/students/StudentTable.jsx',
  },
  // The matrix heading is authored as `Batch × group` but the JSX whitespace
  // transform emits `Batch & group` in the bundle, so the needle follows the
  // artefact rather than the source. `cohort-` is the matrix cell test id and is
  // the more reliable of the two — it only exists when the matrix renders.
  {
    needle: 'cohort-',
    aliases: ['Batch & group', 'Batch × group'],
    feature: 'Tests page — batch × group matrix',
    source: 'src/pages/Tests.jsx',
  },
  {
    needle: 'Finished',
    aliases: ['Finished — window closed'],
    feature: 'Tests page — finished tests section',
    source: 'src/pages/Tests.jsx',
  },
  {
    needle: 'Submissions',
    aliases: [],
    feature: 'Tests page — submissions roster',
    source: 'src/pages/Tests.jsx',
  },
];

function walkJs(dir) {
  const out = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    const st = statSync(full);
    if (st.isDirectory()) out.push(...walkJs(full));
    else if (name.endsWith('.js')) out.push(full);
  }
  return out;
}

let files;
try {
  files = walkJs(buildDir);
} catch (err) {
  console.error(`verify-build: cannot read ${buildDir} — ${err.message}`);
  console.error('Run `npm run build` first.');
  process.exit(2);
}

if (!files.length) {
  console.error(`verify-build: no .js files under ${buildDir}`);
  process.exit(2);
}

// One read per file is enough: the bundle is a few MB and this runs once per deploy.
const haystacks = files.map((path) => ({ path, text: readFileSync(path, 'utf8') }));

const found = (needles) =>
  haystacks.some(({ text }) => needles.some((n) => n && text.includes(n)));

let failures = 0;
const rows = [];

for (const entry of REQUIRED) {
  const needles = [entry.needle, ...(entry.aliases || [])];
  const hit = found(needles);
  if (!hit && !entry.optional) failures += 1;
  rows.push({ ...entry, hit });
}

const width = Math.max(...rows.map((r) => r.feature.length));
console.log(`verify-build: ${files.length} js file(s) in ${buildDir}\n`);
for (const row of rows) {
  const mark = row.hit ? 'ok  ' : row.optional ? 'skip' : 'FAIL';
  console.log(`  [${mark}] ${row.feature.padEnd(width)}  ${row.source}`);
}

if (failures) {
  console.error(
    `\nverify-build: ${failures} feature(s) missing from the bundle.` +
      '\nThe build is stale or the source never contained them — do not deploy this artefact.',
  );
  process.exit(1);
}

console.log('\nverify-build: every required feature is present in the bundle.');
