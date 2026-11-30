// b1-chunk-probe: TEMPORARY, STAGING-ONLY (project npizzzfvbtrlpnxfhqks) measurement function, Revision 11 section 4 (A9).
// Deploy with JWT checking OFF, the same setting as analytics-ingest. Deployed only for D1 and D3, then deleted the same
// session. No database client, no secrets, no environment reads, no logging. The handler and its rules are in ./probe.js.
//
// EXPECTED_RUN_ID is the ONLY line that differs between deployed versions:
//   'locked'              this reviewed file: not a run ID, so every request gets 404
//   'hv-<GITHUB_RUN_ID>'  bound to one waiting D1 or D3 run; reviewed by the owner as a one-line difference before deploy
import { makeProbeHandler } from './probe.js';

const EXPECTED_RUN_ID = 'locked';

Deno.serve(makeProbeHandler(EXPECTED_RUN_ID));
