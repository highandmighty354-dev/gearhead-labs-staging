// LOCAL ONLY, never deployed. Runs the REAL b1-chunk-probe inside Supabase's edge-runtime on 127.0.0.1, exactly as the
// deploy would ship it (bound index.ts + probe.js + the unchanged _shared/analytics-ingest.js), so that
//   - the behaviour checks (checks.mjs) run inside the edge-runtime:      GET  /__checks
//   - hv.py's own D1 and D3 suites can be pointed at it (tests/test_hv.py, RealProbe): POST /functions/v1/b1-chunk-probe
//   node edge_serve.mjs <edge-runtime binary> <run ID or "locked">            -> prints "PORT <n>", then serves until killed
import { mkdtempSync, mkdirSync, writeFileSync, copyFileSync, readFileSync, rmSync } from 'node:fs';
import { spawn } from 'node:child_process';
import { createServer } from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { ROOT, boundVersion } from './bind_probe.mjs';

const [bin, runId] = process.argv.slice(2);
const { files } = boundVersion(runId);
const tmp = mkdtempSync(path.join(os.tmpdir(), 'b1-probe-edge-'));
for (const f of files) {
  mkdirSync(path.dirname(path.join(tmp, 'functions', f.name)), { recursive: true });
  writeFileSync(path.join(tmp, 'functions', f.name), f.content);
}
mkdirSync(path.join(tmp, 'checks'));
copyFileSync(new URL('./checks.mjs', import.meta.url), path.join(tmp, 'checks/checks.mjs'));
const d3 = readFileSync(path.join(ROOT, '.github/hosted-verification/d3-expected.json'), 'utf8');
writeFileSync(path.join(tmp, 'checks/index.ts'), `
import { runChecks } from './checks.mjs';
import { makeProbeHandler, isRunId } from '../functions/b1-chunk-probe/probe.js';
const d3 = ${d3};
Deno.serve(async () => {
  const out = [];
  for (const [name, fn] of runChecks({ makeProbeHandler, isRunId, d3 })) {
    try { await fn(); out.push({ name, ok: true }); } catch (e) { out.push({ name, ok: false, error: String(e && e.message) }); }
  }
  return new Response(JSON.stringify({ deno: Deno.version.deno, results: out }), { headers: { 'content-type': 'application/json' } });
});
`);
const port = await new Promise((res) => { const s = createServer().listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
mkdirSync(path.join(tmp, 'main'));
const worker = (dir) => JSON.stringify(path.join(tmp, dir));
writeFileSync(path.join(tmp, 'main/index.ts'), `
Deno.serve(async (req: Request) => {
  const p = new URL(req.url).pathname;
  const servicePath = p === '/__checks' ? ${worker('checks')} : p === '/functions/v1/b1-chunk-probe' ? ${worker('functions/b1-chunk-probe')} : null;
  if (!servicePath) return new Response(null, { status: 404 });
  const w = await EdgeRuntime.userWorkers.create({ servicePath, memoryLimitMb: 256, workerTimeoutMs: 600000,
    noModuleCache: false, envVars: [], forceCreate: false, cpuTimeSoftLimitMs: 60000, cpuTimeHardLimitMs: 120000, staticPatterns: [] });
  return await w.fetch(req);
});
`);
const child = spawn(bin, ['start', '--main-service', path.join(tmp, 'main'), '--ip', '127.0.0.1', '--port', String(port)],
  { stdio: ['ignore', 'pipe', 'pipe'] });
let log = '';
child.stdout.on('data', (d) => { log += d; });
child.stderr.on('data', (d) => { log += d; });
const stop = () => { try { child.kill('SIGKILL'); } catch (e) { /* gone */ } rmSync(tmp, { recursive: true, force: true }); };
process.on('SIGTERM', () => { stop(); process.exit(0); });
process.on('SIGINT', () => { stop(); process.exit(0); });
child.on('exit', (code) => { console.error('edge-runtime exited ' + code + '\n' + log.slice(-2000)); rmSync(tmp, { recursive: true, force: true }); process.exit(1); });
for (let i = 0; i < 200; i++) {   // wait until it answers
  try { const r = await fetch(`http://127.0.0.1:${port}/nope`); await r.arrayBuffer(); break; } catch (e) { await new Promise((r) => setTimeout(r, 100)); }
}
console.log('PORT ' + port);
