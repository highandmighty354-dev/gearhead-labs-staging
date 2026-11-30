/* b1-chunk-probe: TEMPORARY, STAGING-ONLY measurement function (Revision 11 section 4, approval A9).
 *
 * It reports one thing: how the hosted runtime delivers a request body. It has no database client, reads no secrets or
 * environment variables, logs nothing, keeps no state between requests and returns nothing stored anywhere.
 *
 *   Answers ONLY a POST whose x-probe-run header equals the run ID this version was deployed for, exactly.
 *   Everything else gets 404 with no body: another method, a missing, different or repeated x-probe-run header, or an
 *   x-probe-mode other than the two below.
 *
 *   LOCKED: if the deployed constant is not a run ID (the reviewed file ships with 'locked'), NO request can match, not
 *   even one whose header is the literal constant. The constant is checked to be "hv-" followed by 1-15 digits (the form
 *   the runner sends, hv.py: x-probe-run: hv-<GITHUB_RUN_ID>) BEFORE it is ever compared with a header.
 *
 *   Two modes only (x-probe-mode):
 *     chunks  reads the raw body stream itself, keeping only each chunk's byte length (no bytes are kept), and answers
 *             {"mode":"chunks","chunks":[...],"total":n,"declared_length":n|null,"ms_to_first_chunk":x|null}
 *     decode  passes the request to the UNCHANGED readBodyLimited() of ../_shared/analytics-ingest.js (8,192-byte limit)
 *             and answers {"mode":"decode","outcome":"accepted"|"refused","oversize":bool,"bytes":n,"code_points":[...]}
 *             ("refused" means oversize; code_points are whole Unicode code points of the decoded text, empty when refused)
 *   These are the response shapes in .github/hosted-verification/README.md ("Probe contract"). No size cap of its own
 *   (owner decision A9-3). No cancellation mode.
 *
 *   A body that fails while being read is answered 500 with no body (never 200, and nothing is logged).
 *
 * Exact matching is not authentication: anyone who sends the matching header value is answered. What they get is only
 * measurements of the body they sent. */
import { readBodyLimited, declaredLength } from '../_shared/analytics-ingest.js';

const RUN_ID = /^hv-[0-9]{1,15}$/;

/** True only for a run ID the runner can send: "hv-" followed by 1 to 15 digits, nothing else. */
export function isRunId(value) {
  return typeof value === 'string' && RUN_ID.test(value);
}

const notFound = () => new Response(null, { status: 404 });
const failed = () => new Response(null, { status: 500 });
const reply = (obj) => new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } });

async function chunks(req, now) {
  const declared = declaredLength(req.headers.get('content-length'));
  const sizes = [];
  let total = 0;
  let first = null;
  const t0 = now();
  if (req.body) {
    const reader = req.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!ArrayBuffer.isView(value)) throw new TypeError('request body chunk is not bytes');
      if (first === null) first = now() - t0;
      sizes.push(value.byteLength);   // the length only; the bytes are not kept
      total += value.byteLength;
    }
  }
  return { mode: 'chunks', chunks: sizes, total, declared_length: declared,
           ms_to_first_chunk: first === null ? null : Math.round(first * 10) / 10 };
}

async function decode(req) {
  const r = await readBodyLimited(req);   // unchanged shared code, its own default limit (8,192 bytes)
  return { mode: 'decode', outcome: r.oversize ? 'refused' : 'accepted', oversize: r.oversize, bytes: r.bytes,
           code_points: r.oversize ? [] : Array.from(r.text, (c) => c.codePointAt(0)) };
}

/** The request handler for one deployed version. expectedRunId is the deployed constant. */
export function makeProbeHandler(expectedRunId, { now = () => performance.now() } = {}) {
  const armed = isRunId(expectedRunId);   // locked (or any non-run-ID constant): nothing can ever match
  return async (req) => {
    if (!armed || req.method !== 'POST') return notFound();
    const run = req.headers.get('x-probe-run');   // a repeated header reads as "a, b" and so never matches
    if (run === null || run !== expectedRunId) return notFound();
    const mode = req.headers.get('x-probe-mode');
    try {
      if (mode === 'chunks') return reply(await chunks(req, now));
      if (mode === 'decode') return reply(await decode(req));
    } catch (e) {
      return failed();
    }
    return notFound();
  };
}
