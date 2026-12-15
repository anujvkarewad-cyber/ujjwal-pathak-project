import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { spawnSync } from "node:child_process";

const patcher = fileURLToPath(
  new URL("./apply-student-test-materials.mjs", import.meta.url),
);
const fixture = [
  '              <div style="font-size: 20px; margin-bottom: 10px;">Marks: <b style="color: #047857;">${test.lastScore} / ${maxMarks || test.lastTotal || "?"}</b></div>',
  '              <p style="color:#2563eb; font-weight:bold; margin-bottom:15px;">✅ Answer Uploaded Successfully!</p>',
].join("\n");

test("adds paper and answer sheet after evaluation; exposes suggested only post-upload", async () => {
  const dir = await mkdtemp(join(tmpdir(), "student-test-materials-"));
  const app = join(dir, "app.js");
  try {
    await writeFile(app, fixture);
    const run = () =>
      spawnSync(process.execPath, [patcher, app], { encoding: "utf8" });
    const first = run();
    assert.equal(first.status, 0, first.stderr);
    const output = await readFile(app, "utf8");
    assert.match(output, /Open Question Paper/);
    assert.match(output, /Open Answer Sheet/);
    assert.match(output, /Suggested \/ Marking Scheme/);
    assert.ok(
      output.lastIndexOf("✅ Answer Uploaded Successfully!") <
        output.lastIndexOf("Suggested / Marking Scheme"),
    );
    const second = run();
    assert.equal(second.status, 0, second.stderr);
    assert.equal(
      await readFile(app, "utf8"),
      output,
      "patch application is idempotent",
    );
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});

test("fails closed if upstream app.js markup has drifted", async () => {
  const dir = await mkdtemp(join(tmpdir(), "student-test-materials-"));
  const app = join(dir, "app.js");
  try {
    await writeFile(app, "unrecognized source");
    const result = spawnSync(process.execPath, [patcher, app], {
      encoding: "utf8",
    });
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /Could not find evaluated-card marks anchor/);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
});
