// LOCAL ONLY. Unit tests for supabase/functions/b1-chunk-probe (A9), under Node 18+ (no network, nothing deployed).
//   node --test .github/hosted-verification/probe/probe.test.mjs
// The same checks also run inside Supabase's edge-runtime: see edge_probe.test.sh.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { ROOT, FN_DIR, LOCKED_LINE, SHARED_SHA256, sha256, boundVersion } from './bind_probe.mjs';
import { runChecks } from './checks.mjs';

const { makeProbeHandler, isRunId } = await import(pathToFileURL(path.join(FN_DIR, 'b1-chunk-probe/probe.js')).href);
const INDEX = readFileSync(path.join(FN_DIR, 'b1-chunk-probe/index.ts'), 'utf8');
const PROBE = readFileSync(path.join(FN_DIR, 'b1-chunk-probe/probe.js'), 'utf8');
const D3 = JSON.parse(readFileSync(path.join(ROOT, '.github/hosted-verification/d3-expected.json'), 'utf8'));

// ---- the behaviour checks (shared with the edge-runtime run)
for (const [name, fn] of runChecks({ makeProbeHandler, isRunId, d3: D3 })) test(name, fn);

// ---- source checks (Node only: they read the files)
test('static: no database client, secrets, environment reads, logging, network or other imports', () => {
  const code = (s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');   // comments may name what is absent
  for (const [file, src] of [['index.ts', code(INDEX)], ['probe.js', code(PROBE)]]) {
    for (const bad of [/Deno\.env/, /process\.env/, /createClient/, /supabase-js/, /\bconsole\b/, /\bfetch\s*\(/,
                       /\bWebSocket\b/, /\bDeno\.(?!serve\b)\w+/, /\beval\s*\(/, /\bFunction\s*\(/, /\bimport\s*\(/,
                       /localStorage|caches|KV|openKv/]) {
      assert.doesNotMatch(src, bad, `${file} must not contain ${bad}`);
    }
    const imports = [...src.matchAll(/^\s*import\s[^'"]*['"]([^'"]+)['"]/gm)].map((m) => m[1]);
    assert.deepEqual(imports, file === 'index.ts' ? ['./probe.js'] : ['../_shared/analytics-ingest.js'], `${file} imports`);
  }
  assert.match(code(INDEX), /^Deno\.serve\(makeProbeHandler\(EXPECTED_RUN_ID\)\);$/m);
});

test('static: the shared file is the unchanged Revision 11 file (SHA-256 5687519b...)', () => {
  assert.equal(sha256(readFileSync(path.join(FN_DIR, '_shared/analytics-ingest.js'))), SHARED_SHA256);
});

test('static: the reviewed index.ts is LOCKED, and the locked line occurs exactly once', () => {
  assert.equal(INDEX.split('\n').filter((l) => l === LOCKED_LINE).length, 1);
  assert.equal((INDEX.match(/EXPECTED_RUN_ID\s*=/g) || []).length, 1, 'one assignment only');
});

test('binding: a bound version differs from the reviewed file in exactly one line, the constant', () => {
  const { files, diff } = boundVersion('hv-46345347179');
  const bound = files.find((f) => f.name === 'b1-chunk-probe/index.ts').content.split('\n');
  const orig = INDEX.split('\n');
  assert.equal(bound.length, orig.length);
  const changed = orig.flatMap((l, i) => (l !== bound[i] ? [i] : []));
  assert.equal(changed.length, 1);
  assert.equal(bound[changed[0]], "const EXPECTED_RUN_ID = 'hv-46345347179';");
  assert.deepEqual(diff, [{ line: changed[0] + 1, from: LOCKED_LINE, to: "const EXPECTED_RUN_ID = 'hv-46345347179';" }]);
  assert.equal(files.find((f) => f.name === 'b1-chunk-probe/probe.js').content, PROBE, 'probe.js is never changed');
  assert.equal(sha256(Buffer.from(files.find((f) => f.name === '_shared/analytics-ingest.js').content, 'utf8')), SHARED_SHA256);
  assert.deepEqual(boundVersion('locked').diff, []);
});

test('binding: the helper refuses anything that is not locked or a run ID', () => {
  for (const bad of ['', 'hv-', 'hv-1234567890123456', 'hv-12a', "hv-1'; x", 'HV-1', ' hv-1', 'hv-1\n', 'unlocked']) {
    assert.throws(() => boundVersion(bad), /not a run ID/, JSON.stringify(bad));
  }
});
