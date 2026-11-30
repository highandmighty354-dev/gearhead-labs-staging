// LOCAL ONLY. The b1-chunk-probe behaviour checks, runtime-neutral: run under Node (probe.test.mjs) and inside Supabase's
// edge-runtime (edge_probe.test.sh). No network, no assertions library: plain throws, so both runtimes run identical code.
const RUN = 'hv-123';
const fail = (msg) => { throw new Error(msg); };
const eq = (a, b, msg) => { if (JSON.stringify(a) !== JSON.stringify(b)) fail(`${msg}: got ${JSON.stringify(a)}, want ${JSON.stringify(b)}`); };
const enc = new TextEncoder();

function stream(parts, { errorAfter } = {}) {
  let i = 0;
  return new ReadableStream({
    pull(c) {
      if (errorAfter !== undefined && i === errorAfter) { c.error(new Error('read failed')); return; }
      if (i < parts.length) c.enqueue(parts[i++]); else c.close();
    },
  });
}
// The handler reads only method, headers and body, so a plain object stands in for a Request (and can carry a
// Content-Length header, which a constructed Request may not).
function req({ method = 'POST', run = RUN, mode = 'chunks', headers = [], parts = null, errorAfter } = {}) {
  const h = new Headers();
  if (run !== null) h.append('x-probe-run', run);
  if (mode !== null) h.append('x-probe-mode', mode);
  for (const [k, v] of headers) h.append(k, v);
  return { method, headers: h, body: parts === null ? null : stream(parts, { errorAfter }) };
}
const bytes = (n, fill = 97) => new Uint8Array(n).fill(fill);
async function call(handler, r) {
  const res = await handler(r);
  const text = await res.text();
  return { status: res.status, text, type: res.headers.get('content-type'), json: res.status === 200 ? JSON.parse(text) : null };
}
async function noConsole(fn) {   // the probe must never log: every console method is watched while a check runs
  const names = ['log', 'info', 'warn', 'error', 'debug', 'trace'];
  const saved = names.map((n) => console[n]);
  const calls = [];
  names.forEach((n) => { console[n] = (...a) => calls.push(n); });
  try { await fn(); } finally { names.forEach((n, i) => { console[n] = saved[i]; }); }
  if (calls.length) fail(`the probe logged: ${calls.join(', ')}`);
}

export function runChecks({ makeProbeHandler, isRunId, d3 }) {
  const bound = () => makeProbeHandler(RUN);
  const C = [];
  const check = (name, fn) => C.push([name, () => noConsole(fn)]);

  check('run ID form: "hv-" plus 1-15 digits, nothing else', async () => {
    for (const ok of ['hv-1', 'hv-0', 'hv-123456789012345', 'hv-46345347179']) eq(isRunId(ok), true, ok);
    for (const bad of ['locked', '', 'hv-', 'hv-1234567890123456', 'hv-12a', 'HV-1', ' hv-1', 'hv-1 ', 'hv-1\n', 'hv--1',
                       'hv-1.5', 'hv-１', null, undefined, 123, ['hv-1'], { toString: () => 'hv-1' }]) {
      eq(isRunId(bad), false, JSON.stringify(String(bad)));
    }
  });

  check('LOCKED: with a constant that is not a run ID, every request gets 404, including the literal constant', async () => {
    for (const constant of ['locked', '', 'hv-', 'hv-1234567890123456', 'hv-12a', 'HV-1', 'hv-1\n', null, undefined, 123]) {
      const h = makeProbeHandler(constant);
      for (const run of [String(constant), 'locked', 'hv-1', 'hv-123', '', null]) {
        for (const mode of ['chunks', 'decode', null]) {
          for (const method of ['POST', 'GET']) {
            const r = await call(h, req({ run, mode, method, parts: [bytes(5)] }));
            eq([r.status, r.text], [404, ''], `constant ${JSON.stringify(String(constant))}, header ${JSON.stringify(run)}, ${mode}, ${method}`);
          }
        }
      }
    }
  });

  check('BOUND: only the exact run ID is answered', async () => {
    eq((await call(bound(), req({ parts: [bytes(5)] }))).status, 200, 'exact ID');
    for (const run of ['hv-124', 'hv-12', 'hv-1234', 'hv-0123', 'HV-123', 'hv-123x', 'xhv-123', 'hv-123,hv-123', 'locked',
                       '', 'hv-', null]) {   // (surrounding spaces and control bytes cannot survive HTTP header parsing)
      const r = await call(bound(), req({ run, parts: [bytes(5)] }));
      eq([r.status, r.text], [404, ''], `header ${JSON.stringify(run)}`);
    }
  });

  check('BOUND: a repeated x-probe-run header never matches, even when both copies are the exact ID', async () => {
    const r = await call(bound(), req({ headers: [['x-probe-run', RUN]], parts: [bytes(5)] }));
    eq([r.status, r.text], [404, ''], 'repeated header');
  });

  check('BOUND: any method but POST gets 404', async () => {
    for (const method of ['GET', 'HEAD', 'PUT', 'PATCH', 'DELETE', 'OPTIONS', 'post']) {
      eq((await call(bound(), req({ method }))).status, 404, method);
    }
  });

  check('BOUND: only the two modes; anything else gets 404', async () => {
    for (const mode of [null, '', 'CHUNKS', 'chunk', 'Decode', 'cancel', 'chunks,decode', 'de code']) {
      const r = await call(bound(), req({ mode, parts: [bytes(5)] }));
      eq([r.status, r.text], [404, ''], `mode ${JSON.stringify(mode)}`);
    }
  });

  check('chunks: the length of every delivered chunk, the total and timing; exactly the README fields', async () => {
    const r = await call(bound(), req({ parts: [bytes(3), bytes(5), bytes(7), bytes(1)] }));
    eq(r.status, 200, 'status');
    eq(r.type, 'application/json', 'content type');
    eq(Object.keys(r.json), ['mode', 'chunks', 'total', 'declared_length', 'ms_to_first_chunk'], 'fields');
    eq([r.json.mode, r.json.chunks, r.json.total, r.json.declared_length], ['chunks', [3, 5, 7, 1], 16, null], 'values');
    if (typeof r.json.ms_to_first_chunk !== 'number' || r.json.ms_to_first_chunk < 0) fail('ms_to_first_chunk is not a number');
  });

  check('chunks: declared_length is the received Content-Length as a number, null when absent', async () => {
    eq((await call(bound(), req({ headers: [['content-length', '16']], parts: [bytes(16)] }))).json.declared_length, 16, 'declared');
    eq((await call(bound(), req({ parts: [bytes(16)] }))).json.declared_length, null, 'absent');
    eq((await call(bound(), req({ headers: [['content-length', 'abc']], parts: [bytes(16)] }))).json.declared_length, null, 'junk');
  });

  check('chunks: an empty body gives no chunks, total 0 and no first-chunk time', async () => {
    const r = await call(bound(), req({ parts: null }));
    eq([r.json.chunks, r.json.total, r.json.ms_to_first_chunk], [[], 0, null], 'empty');
  });

  check('chunks: no size cap - the 1 MiB D1 body and a 3 MiB body are counted in full', async () => {
    const mib = Array.from({ length: 16 }, () => bytes(65536));
    eq((await call(bound(), req({ parts: mib }))).json.total, 1048576, '1 MiB');
    const r = await call(bound(), req({ parts: Array.from({ length: 48 }, () => bytes(65536)) }));
    eq([r.json.total, r.json.chunks.length], [3145728, 48], '3 MiB');
  });

  check('chunks: the body is never echoed', async () => {
    const r = await call(bound(), req({ parts: [enc.encode('SENTINEL-7f3a-'.repeat(50))] }));
    if (r.text.includes('SENTINEL')) fail('the reply contains body bytes');
  });

  check('decode: every d3-expected.json case decodes to its expected code points, accepted', async () => {
    eq(d3.cases.length, 6, 'd3-expected.json has six cases');
    for (const c of d3.cases) {
      const r = await call(bound(), req({ mode: 'decode', parts: [new Uint8Array(c.bytes)] }));
      eq(Object.keys(r.json), ['mode', 'outcome', 'oversize', 'bytes', 'code_points'], `${c.id} fields`);
      eq([r.json.mode, r.json.outcome, r.json.oversize, r.json.bytes], ['decode', 'accepted', false, c.bytes.length], c.id);
      eq(r.json.code_points, c.code_points, `${c.id} code points`);
    }
  });

  check('decode: a character split across chunks decodes once; a leading byte-order mark is removed', async () => {
    const all = enc.encode('a€b𝄞c');   // € is 3 bytes, 𝄞 is 4
    const r = await call(bound(), req({ mode: 'decode', parts: [all.slice(0, 2), all.slice(2, 6), all.slice(6)] }));
    eq(r.json.code_points, [0x61, 0x20ac, 0x62, 0x1d11e, 0x63], 'split characters');
    const bom = await call(bound(), req({ mode: 'decode', parts: [new Uint8Array([0xef, 0xbb, 0xbf, 0x41])] }));
    eq(bom.json.code_points, [0x41], 'BOM removed');
  });

  check('decode: readBodyLimited\'s own 8,192-byte limit (8,192 accepted, 8,193 refused with no code points)', async () => {
    const ok = await call(bound(), req({ mode: 'decode', parts: [bytes(4096), bytes(4096)] }));
    eq([ok.json.outcome, ok.json.oversize, ok.json.bytes, ok.json.code_points.length], ['accepted', false, 8192, 8192], '8192');
    const over = await call(bound(), req({ mode: 'decode', parts: [bytes(4096), bytes(4097)] }));
    eq([over.json.outcome, over.json.oversize, over.json.code_points], ['refused', true, []], '8193');
  });

  check('a body that fails while being read gets 500 with no body, in both modes', async () => {
    for (const mode of ['chunks', 'decode']) {
      const r = await call(bound(), req({ mode, parts: [bytes(3), bytes(3)], errorAfter: 1 }));
      eq([r.status, r.text], [500, ''], mode);
    }
  });

  check('no state between requests: the same request gives the same answer twice', async () => {
    const h = bound();
    const a = await call(h, req({ mode: 'decode', parts: [enc.encode('xyz')] }));
    const b = await call(h, req({ mode: 'decode', parts: [enc.encode('xyz')] }));
    eq(a.json, b.json, 'repeat');
  });

  return C;
}
