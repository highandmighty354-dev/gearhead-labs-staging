# Hosted verification (A4)

The manual, approval-gated workflow that runs the hosted TEST tests of the **Hosted TEST Verification Procedure,
revision 10** (`Hosted-TEST-Verification-Procedure-C1-B1-revision-10.md`, SHA-256 `7df81020…c482`) against the staging
project. **P3 follows revision 11**, committed here as `.github/hosted-verification/Hosted-TEST-Verification-Procedure-C1-B1-revision-11.md` (SHA-256 `f10b68b3b2df3fe0e77b610dc0ec79b129130b08760d64176c4c64a5e93073e1`), which changes P3 only. **A4 only adds this capability.** Running any suite is a separate approval (A10). Nothing here deploys,
configures or opens anything.

- Workflow: `.github/workflows/hosted-verification.yml`
- Runner: `hv.py`; shell checks: `checks.sh`; pinned database driver: `requirements.txt`; D3 expectations: `d3-expected.json`
- Local tests and stand-ins: `tests/`

## What one run does

1. **Preflight** (no secret, no approval, **no HTTP request**). It checks:
   - manual start from `main`, first attempt;
   - the typed ref, with the same four-way target check the migration workflow uses (production refused);
   - `ANALYTICS_TEST_ORIGIN` and the suite's prerequisites;
   - the `staging-db` Environment: only the owner may approve, and only `main` may use it;
   - that no other staging migration, validation or hosted-verification run is queued or running (a point-in-time
     check, not a lock; see "Concurrency" below);
   - TLS of the database pooler against the pinned Supabase roots.
2. **Verify** waits for the owner's approval in `staging-db`. It then:
   - repeats every check above;
   - installs the hash-pinned `psycopg`;
   - re-checks TLS;
   - in the **one step that receives the password** (and, for R2 only, `SUPABASE_ACCESS_TOKEN`), builds the masked
     `verify-full` connection string exactly as the migration workflow does and runs the selected suite.
3. **Evidence** is uploaded as the run's artifact (always, also after a refusal). It holds two files:
   - one timestamped JSON evidence file;
   - one raw client log (sizes and timings only).

Before writing, the runner refuses to save anything that contains:
- the password or connection string;
- a key-like string;
- an IP address.

Request bodies are never recorded.

**Concurrency.** This workflow uses the same repository-wide group, `staging-migrations`, as the migration and
validation workflows, with `cancel-in-progress: false`. In GitHub's rules, that means:
- At most one run in the group is in progress, and a running one is never cancelled.
- At most one more waits as pending. If a newer run joins the group while one is pending, GitHub cancels the pending
  run and the newer one takes its place.

So start one staging run at a time. The "no other run" check above is a point-in-time check made twice per run
(before and after approval); it is not an atomic lock.

Exit status: `0` = PASS (D2: VERIFIED); `3` = INCOMPLETE: every observed result as expected, but the function-log
evidence Revision 11 requires was unavailable (still not a pass); `2` = the suite ran and the verdict is anything else;
`1` = refused or error. Every run that is not `0` shows red, so its verdict gets read.

## Suites (one per run; no "all" option)

| Suite | Needs | What it does | Database writes by the workflow |
|---|---|---|---|
| P1-P2 | nothing | Read-only:<br>• sequence (cache, increment, cycle, serial identity)<br>• `version()`<br>• default isolation<br>• overrides for `postgres`, `authenticator`, `service_role` and the database<br>• both `cron.job` rows and schedules | none |
| D1 | A9 probe | Probe `chunks` mode: 1 KB, 8,192, 8,193, 64 KB and 1 MB. Each is sent three ways:<br>• honest `Content-Length`<br>• chunked<br>• slow chunked (4 KB every 100 ms) | none |
| D3 | A9 probe | Probe `decode` mode:<br>• the five B2-7 invalid sequences<br>• the leading BOM<br>• the B2-7 batch with BOM and invalid bytes<br>• the B2-11 character split across chunks | none |
| D4 | A7 receiver, A8 window | B8192, B8193, BLIE, B9000. Each in its own window with:<br>• headroom check<br>• before/after snapshots<br>• event-ID check<br>• exact `analytics_ingest_stats` delta | none |
| D2 | A7, A8 | Two windows:<br>• **O**: 10,485,760 B, chunked, 64 KB every 100 ms, 30 s after the response<br>• **C**: 4,096 B with its true length | none |
| P3 | A7, A8 | • Session A: `analytics_rollup(today)`, holds the lock<br>• L1 sent through the receiver during the hold<br>• a monitor session watches `pg_locks`; A keeps the lock at least 1.5 s after the identified ingest is seen waiting, then commits<br>• then `analytics_rollup_pending()` | `analytics_rollup(today)`, `analytics_rollup_pending()` |
| P4 | A7, A8 | About 20 minutes, 250 events in 63 requests (about 3 a minute), repeats included<br>• `cron.job_run_details` for the window<br>• final pending rollup | `analytics_rollup_pending()` |
| R2 | A7 receiver; A8 window **not** open; `SUPABASE_ACCESS_TOKEN` | Revision 11 **R2 / A14** (also used for **R4** at close), see "R2: switch-off verification" below:<br>• function settings read from the Supabase Management API: refused, with nothing sent, unless the switch is absent<br>• exactly one synthetic TEST batch in its own window (headroom, before/after snapshots, event-ID check, statistics delta in every environment, whole-table totals)<br>• settings re-read afterwards | none |

Every event goes through the HTTP receiver. The runner never inserts into an analytics table. P3 sends L1 only through the
real HTTP receiver, as revision 11 requires; there is no direct `analytics_ingest()` alternative, because one would hide a
receiver problem.

## Owner-set repository variables (not set by A4)

| Variable | Value | Set when |
|---|---|---|
| `ANALYTICS_TEST_ORIGIN` | the TEST website origin, e.g. `https://host` (owner's choice; never production) | after the owner chooses it; must equal the receiver's `ANALYTICS_ALLOWED_ORIGINS` (A7) |
| `HV_PROBE_STATUS` | exactly `deployed-under-A9` | after A9 deploys the probe; clear it when A9 deletes it |
| `HV_RECEIVER_STATUS` | exactly `deployed-under-A7` | after the A7 deploy |
| `HV_TEST_WINDOW` | exactly `open-under-A8` | after A8 opens the window; clear it at A11 close |

These are **attestations**: for D1–P4 the workflow cannot read function settings or the deployed source. R2 is the
exception for the switch (next section): it reads the function settings itself and does not trust a variable for them.

After approval, it checks what it can:
- **Receiver:** an `OPTIONS` preflight must answer 204 and allow the TEST origin. This happens before the kill switch,
  with no body read and no database call.
- **Probe:** the first probe request must not answer 404.
- **Window:** cannot be checked without an ingest. If B8192 returns 204 with no effect, D4 stops and reports "not
  determined (the switch may be off)".

## R2: switch-off verification (revision 11 R2 / A14, and R4)

Revision 11 step 5: one synthetic TEST batch to the receiver while `ANALYTICS_INGEST_ENABLED` is unset; expected 204 and
no change to `analytics_events` or `analytics_ingest_stats` ("The 204 is not evidence by itself"). Step 8 (R4) repeats
it at close with a new run-unique event ID, which here is simply a new R2 run.

**Environment secret** `SUPABASE_ACCESS_TOKEN`, in `staging-db`. The three parts are kept apart:

- **What the owner must configure:** a scoped Supabase access token, limited to the staging project
  `npizzzfvbtrlpnxfhqks` only, with only **Edge Function Secrets: Read** (fine-grained permission
  `edge_functions_secrets_read`). Never a classic token, which carries the account's full access to every project.
- **What the workflow and runner check:**
  - the secret is present; R2 refuses without it;
  - it reaches only the run step, only when the suite is R2, and only the runner reads it;
  - it is never printed and is on the evidence never-write list;
  - every request is built for the verified staging ref, and production's ref is refused;
  - an HTTP 401 or 403 from the API refuses the run.
- **What the runner cannot verify:** the token's actual project scope and permissions. Supabase does not report them to
  the runner, so a broader token would still work. Limiting it is the owner's responsibility.

**What that token can access, if configured as required.** Per Supabase's permission table
(docs/guides/platform/personal-access-tokens), Edge Function Secrets: Read unlocks one Management API endpoint, "List
all secrets", for the projects the token is scoped to. It cannot create, change or delete secrets (that is Read-write),
or read logs, functions or the database. Through that endpoint it sees the **name and SHA-256 digest of each secret
the endpoint returns for the staging project**: the user-defined Edge Function secrets, such as `ANALYTICS_ENV`. It
does not see plaintext values (below).

**User-defined secrets and Supabase's injected `SUPABASE_*` variables are different things:**
- Supabase injects default variables into every Edge Function (`SUPABASE_URL`, `SUPABASE_ANON_KEY`,
  `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_DB_URL` and others; supabase.com/docs/guides/functions/secrets). The owner
  does not create them.
- Supabase's Terraform provider documents the `SUPABASE_` prefix as reserved: such names "cannot be created, updated,
  or deleted via the management API", and the provider filters any of them out of its reads and imports.
- Whether this endpoint lists any of the injected defaults, and what their `value` field would hold, is **not
  documented**. This README makes no claim either way.
- The runner does not depend on it: it records only `ANALYTICS_*` names plus a count of all names, and puts every value
  it receives, whatever the name, on its never-write list.

**Endpoint and verified response.** `GET https://api.supabase.com/v1/projects/<TEST_REF>/secrets`, certificate and
hostname verified, no redirects. The response is an array of `{name, value, updated_at}`:
- **Field names and types:** supabase.com/docs/reference/api/v1-list-all-secrets. `name` and `value` are required
  strings, `updated_at` optional. That page does not say what `value` holds.
- **What `value` holds:** the **lowercase hex SHA-256 digest of the plaintext, never the plaintext**. The evidence is
  Supabase's own Terraform provider, which reads this endpoint (github.com/supabase/terraform-provider-supabase,
  `internal/provider/edge_function_secrets_resource.go` at `b7a7964`):
  - it states "The Supabase management API only returns SHA-256 hashes of secret values";
  - it states "the value field contains the digest not the actual secret";
  - it detects drift by comparing that field with `hex(sha256(plaintext))`.

  Supabase's Terraform reference on supabase.com (`secret_digests`) describes the same comparison.

**What the runner receives and does.** In memory only: the token from its environment, and the response, meaning the
name, digest and timestamp of every secret the endpoint returns. It:
- refuses an answer that does not match the documented schema (every item needs a string `name` and `value`);
- records setting **names only** (the `ANALYTICS_*` names and a count of the others) and yes/no results. No value,
  digest or timestamp is printed, logged or written;
- compares exactly two digests in constant time: `ANALYTICS_ENV` must be SHA-256(`test`) and `ANALYTICS_ALLOWED_ORIGINS`
  must be SHA-256(`ANALYTICS_TEST_ORIGIN`). A value that is not a 64-character lowercase hex digest is never compared
  and counts as unverified. So if the API ever returned plaintext, R2 would refuse, not compare it;
- registers every value it receives on its never-write list before any other check. Evidence that would contain one,
  or the token, is refused, not written;
- reports errors by type only (for example `OSError`), so a network or parsing error cannot carry the response, a
  value or the token into the workflow log.

**Order and verdict:**
1. Settings read. **Refused, nothing sent**, if the token is missing or rejected, the API cannot be reached or answers
   anything unexpected, or the configuration differs from revision 11 T7: `ANALYTICS_INGEST_ENABLED` present (any
   spelling), `ANALYTICS_ADDRESS_SOURCE` present, `ANALYTICS_ENV` or `ANALYTICS_ALLOWED_ORIGINS` missing or not the
   expected digest, any other `ANALYTICS_*` name, or a duplicate name.
2. Whole-table totals, then one evidence window around exactly one POST (no `OPTIONS` preflight: R2 sends one request).
3. Totals again, then the settings re-read.

**PASS** needs all of: HTTP 204; no row for the event ID; no new row at all; no statistics change in any environment;
unchanged totals; the switch still verified OFF afterwards. A stored row or the switch found set afterwards is **FAIL**;
another traffic source, a rate limit, or a failed re-read is **INCONCLUSIVE**. Never a pass by default.

**Not covered:** this token cannot read function logs (R2 doesn't use `SUPABASE_LOGS_TOKEN`). Revision 11's
function-log evidence for the window (`analytics-ingest: disabled`) is read separately (dashboard or connector) and
reported with the run.

## Function-log evidence (D4, D2)

Revision 11 asks D4 for the receiver's function log per request (B9000: `analytics-ingest: too large` and **no database
call**; the other three: **no log line**), and D2 for the log lines of the O and C windows. The runner reads them itself
when the optional environment secret **`SUPABASE_LOGS_TOKEN`** (in `staging-db`) is set: a Supabase access token with
only the **Analytics logs: Read** permission (fine-grained `analytics_logs_read`). It reaches the D4 and D2 runs only.

- **Endpoint:** read-only `GET https://api.supabase.com/v1/projects/<TEST_REF>/analytics/endpoints/logs` (ClickHouse
  SQL; at most 24 hours per query, rounded to the minute). The range is the suite's own span plus 90 s each side.
- **Columns:** fixed. Time, request id, method, path, status, the `Content-Length` the platform delivered to the
  function, and the function's own messages (`event_type` = Log). Never addresses, locations, user agents or bodies; a
  message that looks like an address is withheld. The token is on the evidence never-write list.
- **Waiting:** the logs arrive after a delay, so the runner waits until 90 s after the last request, then polls every
  15 s for up to 5 minutes until every request it sent appears.
- **Attribution is exact or not made.** The logs must show exactly as many receiver requests as the run sent, in the
  same order, with the same methods and statuses (and the same request id where the response carried one). More
  requests than sent: another traffic source, not attributed.
- **"No database call"** is shown from the API logs: the receiver's `analytics_ingest` call is a PostgREST request.
  B8192, B8193 and BLIE are the positive control (each must show exactly one call). If they don't, the absence for
  B9000 proves nothing and D4 stays NOT FULLY PASSED.
- **Results:**
  - D4 **PASS** (exit 0) only when all four requests are as expected *and* the log matches Revision 11's table.
  - A different line, a missing `too large`, or a database call after B9000 is **FAIL** (exit 2).
  - If the log shows the platform delivered a different `Content-Length` than was sent (for example it added one to
    the chunked B8193), Revision 11 says that request "isn't the one intended": **INCONCLUSIVE** (exit 2).
  - D2 **VERIFIED** (exit 0) only with O "1. Rejected, nothing inserted", C accepted, and both windows' log lines
    attributed (Revision 11 "Verified means"). Cancellation stays "not verifiable on the hosted platform".
  - Expected results without usable logs: **exit 3**. The run is still red, labelled INCOMPLETE, never a pass.

## Synthetic IDs (T10)

Fixed format: `0a000000-<suite>-4<seq>-8<kind>-<run id as 12 hex digits>`.
- Suite codes: P1-P2 `0012`, D1 `00d1`, D3 `00d3`, D4 `00d4`, D2 `00d2`, P3 `00f3`, P4 `00f4`, R2 `00a2`.
- Kinds: event 0, vid 1, sid 2, pv 3.

The run ID makes every ID unique to the run, and re-runs are refused. Every window also checks that its IDs do not
already exist. D2's **O** and **C** are two separately generated random IDs in the same `0a000000-` range. `env` is
always `test`. The User-Agent is a plain browser string so the receiver does not flag the synthetic events as bots.

## Probe contract (A9 must match it; the runner checks it)

Request: `POST https://<TEST_REF>.supabase.co/functions/v1/b1-chunk-probe`, with these headers:
- `x-probe-run: hv-<run id>`
- `x-probe-mode: chunks | decode`

Anything else gets a 404.

Responses (`200`, JSON):
- **chunks:** `{"mode":"chunks","chunks":[<byte length per chunk>],"total":n,"declared_length":n|null,"ms_to_first_chunk":x|null}`
- **decode:** `{"mode":"decode","outcome":"accepted"|"refused","oversize":bool,"bytes":n,"code_points":[<integers>]}`,
  decoded by the unchanged `readBodyLimited()`.

A reply in another shape is reported as **not determined**. Revision 10 doesn't define this wire format, so **this
contract is an A4 assumption for the owner to confirm in A9.**

**Implementation (A9, not deployed):** `supabase/functions/b1-chunk-probe/` (`index.ts` + `probe.js`, importing the unchanged
`supabase/functions/_shared/analytics-ingest.js`, SHA-256 `5687519b…`). Staging repository only.
- `index.ts` holds the one line that differs between deployed versions: `const EXPECTED_RUN_ID = 'locked';`.
- **Locked:** the probe checks that this constant is `hv-` plus 1–15 digits *before* comparing it with any header, so
  `locked` matches nothing, not even a request whose header is `locked`. Every request gets 404.
- **Bound:** for each waiting D1 or D3 run, `probe/bind_probe.mjs hv-<GITHUB_RUN_ID>` prints the one-line difference and
  the SHA-256 of every file to deploy. The owner reviews that line before the deploy.
- **Exact matching is not authentication.** A repeated header never matches. A body that fails while being read gets 500
  with no body. The probe has no size cap of its own (A9-3) and logs nothing.
- **Local tests** (no network; nothing deployed):
  - `node --test probe/probe.test.mjs`: behaviour, static and binding checks under Node.
  - `HV_TEST_EDGE_RUNTIME=<edge-runtime binary> python3 tests/test_hv.py RealProbe RealProbeEdge`: hv.py's own D1 and
    D3 suites against the real probe, under Node and inside Supabase's edge-runtime, plus the behaviour checks inside that
    runtime.

## Known limitations (also written into every evidence file that they affect)

- **P3 (revision 11):** once the monitor sees the session identified as `analytics_ingest` waiting on Session A's
  lock, A keeps the lock until a `pg_locks` sample taken at least 1.5 s later still shows A holding it and the same
  session waiting. Then A commits.
  - **Pass** needs every check: the same identified ingest seen waiting continuously for at least 1.5 s and under
    3 s; a `pg_locks` snapshot showing A holding and the ingest waiting; A's total lock hold under 3 s; L1 above A's
    watermark; the next run reopening today; and the rollup consistency checks. Any failed check gives
    `FAIL: <checks>`.
  - Wait times come from `pg_locks` sample times only, never from HTTP timing. A's total hold uses its upper bound
    (rollup call to COMMIT returned).
  - **INCONCLUSIVE**, with the reason, when: no waiter was seen; the identified waiter appeared too late (none within
    1.25 s of the rollup call, which keeps A's total hold under 3 s); the waiter couldn't be identified; more than one
    session waited; or the interval can't be established (no sample after the wait, or a gap over 0.25 s between
    samples). Repeat only with a new run-unique L1.
- **P3 identification:** this needs the database user to see other sessions' query text. Without it, the 1.5 s never
  starts and P3 is INCONCLUSIVE; a lock wait is never inferred from HTTP timing.
- **D4 BLIE:** over HTTP/1.1, the bytes after `Content-Length: 100` are not part of the request; a server sees them as
  a malformed second message.
  - Node's HTTP server answers that with its own `400 Bad Request` by default, and drops the receiver's 204 still in
    progress. That was the cause of the earlier local 400.
  - The local harness (`tests/real_receiver.mjs`) now lets the receiver's answer go out first, then closes the
    connection, and logs the parse error. The unmodified receiver answers 204, with `bad_batch` +1 and no row.
  - How the hosted platform treats the trailing bytes is unknown until A10. Its status is reported literally, and
    400 is never accepted.
- **D4 B9000 and D2 logs:** without `SUPABASE_LOGS_TOKEN` (or when the logs can't be read or attributed), D4 is at
  best "NOT FULLY PASSED … B9000 function-log evidence unavailable" and D2 at best "NOT FULLY VERIFIED: function-log
  evidence unavailable; …" (exit 3). See "Function-log evidence (D4, D2)".
- **D2:** cancellation is **not verifiable on the hosted platform** (Revision 10), with or without the logs.
- **P2:** shows defaults only.

## Local tests (no network beyond 127.0.0.1)

The local setup is a PostgreSQL 17 database named `postgres`, initialised in this order:
1. `premium-foundation/tests/sql/000_hosted_supabase_shim.sql`, as `supabase_admin`;
2. the 21 migrations, as `postgres`;
3. `tests/standin_db.sql`, as `supabase_admin`.

Then run:

```
python3 .github/hosted-verification/tests/test_hv.py           # unit + main() refusals (+ integration if configured)
HV_TEST_PG_URL=postgresql://postgres@127.0.0.1:PORT/postgres \
HV_TEST_PG_ADMIN_URL=postgresql://supabase_admin@127.0.0.1:PORT/postgres python3 .github/hosted-verification/tests/test_hv.py
bash .github/hosted-verification/tests/test_checks.sh          # checks.sh, with a fake GitHub API
python3 .github/hosted-verification/tests/test_workflow.py     # workflow structure
```

The optional `RealReceiver` tests run D4, D2 and P3 against the **unmodified** receiver. They need two settings:
- `HV_TEST_REAL_RECEIVER_JS`: the path to gearhead-labs `supabase/functions/_shared/analytics-ingest.js`
  (`5687519b…`, checked);
- `NODE_PATH`: the location of the npm package `pg`.
