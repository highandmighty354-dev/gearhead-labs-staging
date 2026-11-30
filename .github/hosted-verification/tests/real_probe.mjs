// LOCAL TEST ONLY: serves the REAL b1-chunk-probe handler (supabase/functions/b1-chunk-probe/probe.js, with the unchanged
// _shared/analytics-ingest.js) on 127.0.0.1 under Node, bound to one run ID, so hv.py's D1 and D3 suites can be run against
// the real code. The same suites also run against the probe inside Supabase's edge-runtime (probe/edge_serve.mjs).
//   node real_probe.mjs <run ID or "locked">        -> prints "PORT <n>"
import http from 'node:http';
import { Readable } from 'node:stream';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { boundVersion, FN_DIR } from '../probe/bind_probe.mjs';

const runId = process.argv[2];
boundVersion(runId);   // refuses anything that is not "locked" or a run ID, as the deploy helper does
const { makeProbeHandler } = await import(pathToFileURL(path.join(FN_DIR, 'b1-chunk-probe/probe.js')).href);
const handler = makeProbeHandler(runId);
const srv = http.createServer(async (req, res) => {
  if (req.url !== '/functions/v1/b1-chunk-probe') { res.writeHead(404); res.end(); return; }
  const hasBody = !['GET', 'HEAD', 'OPTIONS'].includes(req.method);
  const request = new Request('http://127.0.0.1' + req.url, { method: req.method, headers: req.headers,
    ...(hasBody ? { body: Readable.toWeb(req), duplex: 'half' } : {}) });
  const r = await handler(request);
  res.writeHead(r.status, Object.fromEntries(r.headers));
  res.end(Buffer.from(await r.arrayBuffer()), () => { if (hasBody) req.destroy(); });
});
srv.listen(0, '127.0.0.1', () => console.log('PORT ' + srv.address().port));
