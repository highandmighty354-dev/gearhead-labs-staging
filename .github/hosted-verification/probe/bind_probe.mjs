// LOCAL ONLY, never deployed. Builds the run-bound version of b1-chunk-probe/index.ts for one waiting D1 or D3 run, so the
// owner reviews exactly one changed line before that version is deployed (A9 package, A9-1). Prints the bound file, the
// one-line difference and the SHA-256 of every file to deploy. It changes nothing on disk and contacts nothing.
//   node .github/hosted-verification/probe/bind_probe.mjs hv-<GITHUB_RUN_ID>
//   node .github/hosted-verification/probe/bind_probe.mjs locked      (the reviewed file itself, for the locked deploy)
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
export const FN_DIR = path.join(ROOT, 'supabase/functions');
export const LOCKED_LINE = "const EXPECTED_RUN_ID = 'locked';";
export const SHARED_SHA256 = '5687519b0a81b30864b9a2d92a1c90f28beadcd080144b11a1098156fd22dd10';   // Revision 11, section 1
const RUN_ID = /^hv-[0-9]{1,15}$/;

export const sha256 = (b) => createHash('sha256').update(b).digest('hex');

/** Returns { files, diff } for runId ('locked' or 'hv-<digits>'). Throws on anything else. */
export function boundVersion(runId) {
  if (runId !== 'locked' && !RUN_ID.test(runId)) throw new Error(`not a run ID: ${JSON.stringify(runId)}`);
  const reviewed = readFileSync(path.join(FN_DIR, 'b1-chunk-probe/index.ts'), 'utf8');
  const lines = reviewed.split('\n');
  const at = lines.flatMap((l, i) => (l === LOCKED_LINE ? [i] : []));
  if (at.length !== 1) throw new Error(`the reviewed index.ts must contain the locked line exactly once (found ${at.length})`);
  const newLine = `const EXPECTED_RUN_ID = '${runId}';`;
  const bound = lines.map((l, i) => (i === at[0] ? newLine : l)).join('\n');
  const shared = readFileSync(path.join(FN_DIR, '_shared/analytics-ingest.js'));
  if (sha256(shared) !== SHARED_SHA256) throw new Error('_shared/analytics-ingest.js is not the Revision 11 file');
  const files = [
    { name: 'b1-chunk-probe/index.ts', content: bound },
    { name: 'b1-chunk-probe/probe.js', content: readFileSync(path.join(FN_DIR, 'b1-chunk-probe/probe.js'), 'utf8') },
    { name: '_shared/analytics-ingest.js', content: shared.toString('utf8') },
  ];
  const diff = runId === 'locked' ? [] : [{ line: at[0] + 1, from: LOCKED_LINE, to: newLine }];
  return { files, diff };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { files, diff } = boundVersion(process.argv[2] ?? '');
  for (const d of diff) console.log(`index.ts line ${d.line}:\n- ${d.from}\n+ ${d.to}`);
  if (!diff.length) console.log('index.ts: unchanged (locked)');
  for (const f of files) console.log(`${sha256(Buffer.from(f.content, 'utf8'))}  ${f.name}`);
}
