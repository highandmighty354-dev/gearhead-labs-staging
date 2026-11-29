# Gearhead Labs analytics — C1/B1 reproducibility procedure and hosted TEST verification plan (revision 3, 2026-11-26)

Supersedes revision 2 (changes: D2 only, §3.4) and the plan sections of "C1/B1 Documentation, Reproducibility and Hosted TEST
Plan" (revision 1, same date).
**Plan only. Nothing here is authorized.** No hosted project is contacted, no migration is applied or dispatched, no function or
probe is deployed. Labels: **[V]** verified from the C1/B1 patch or by a local run, **[A]** assumption, **[U]** not established
(the outcome must be observed, not predicted).

## 0. Subject of the plan

| Item | Value |
|---|---|
| Base commit (PR #29 head) | `e806ec6d026ea898d3d013ee55aab65792c9a24c` |
| C1/B1 patch `c1-b1.patch` | SHA-256 `e4256f0c98275d0e7d85c63761e151729478119c123ec465c3102385317388ba` |
| Delivered package `gearhead-analytics-c1-b1-local.zip` | SHA-256 `194f49c63d9b4fe2cd13482821f29847c79f6b7930b723ce0275e7749d4be48e` |
| `supabase/migrations/0501_analytics.sql` (patched) | `8762f0fe793f10404d744befdaef35aafc9424409a5206ac162fa20392fc8098` |
| `supabase/functions/_shared/analytics-ingest.js` (patched) | `5687519b0a81b30864b9a2d92a1c90f28beadcd080144b11a1098156fd22dd10` |
| `premium-foundation/tests/analytics.test.js` (patched) | `7cc1358b698e703869d83fce06c4e1190847fba60ea8528d48ba2c58e392a4e5` |
| `premium-foundation/evidence/analytics-test-results.json` (patched) | `a2e41899ab2e405f9910438cfb788d813f4c5cabc1c21aa67f99967f168dcb47` |

The patch is unmerged, unreleased and undeployed.

## 1. Migration order: 0410 and 0501 (clarification)

- **0410 is a process prerequisite, not a schema dependency of 0501.** [V] The patched `0501_analytics.sql` references no
  object that 0410 creates or changes (no `formula_versions`, no `calculation_records`, no mention of 0410). 0501 would apply
  to a database without 0410.
- **Why 0410 still comes first in the proposed sequence:**
  - Migrations are recorded and applied in version order (0410 < 0501).
  - The staging workflow is built around that order. Stage 2 expects exactly `0410_…` pending, and staging validation accepts
    only 19 or 20 recorded migrations.
  - Applying 0501 first would leave 0410 out of order. Whether the Supabase CLI would then refuse it, or need an override,
    is [A] (not tested).
  - So the proposed sequence is 0001–0409 (already on staging) → 0410 → 0501. A missing or withdrawn 0410 stops the proposed
    stage 3.
- **Neither migration is authorized for application** on staging, TEST or production. Nothing in this plan applies,
  dispatches or prepares either one.

## 2. Reproducibility procedure (for an independent reviewer)

**[V] Executed end to end on 2026-11-26** from a fresh GitHub clone and the delivered package, reusing nothing from the
author's working copy. The results below are from that run.

**Environment (as tested):**
- Linux x86_64, Node 22.23.4, npm 10.9.9.
- PostgreSQL 16 server programs (16.15 tested; `run-tests.sh` needs 14 or later). The runner starts a throwaway cluster on a
  Unix socket and contacts nothing.
- When running as root, a `postgres` OS user must exist (`runuser` is used).
- `TZ=UTC`.
- Browser suites: Playwright 1.63.0 with Chromium installed globally, and npm-registry access (the dashboard test downloads
  and verifies the pinned supabase-js).

**Steps:**
1. `git clone https://github.com/highandmighty354-dev/gearhead-labs.git && cd gearhead-labs`
2. `git fetch origin feature/analytics-dashboard && git checkout --detach e806ec6d026ea898d3d013ee55aab65792c9a24c`
3. Unzip the package elsewhere, then `sha256sum -c MANIFEST.sha256` (13 files). Compare the zip and patch hashes with §0.
4. `git apply --check <pkg>/c1-b1.patch && git apply <pkg>/c1-b1.patch`, then `sha256sum` the four files and compare with
   §0 / `HASHES.txt`. This identifies the exact version tested.
5. `cd premium-foundation && npm ci && cd ..` (pg 8.13.1 from the lock file).
6. `TZ=UTC bash premium-foundation/tests/run-tests.sh`
7. `node premium/tests/analytics-dashboard.test.js`, `node premium/tests/frontend.test.js`,
   `node premium/tests/analytics-client.test.js`

**Expected results** (all observed in the 2026-11-26 run) [V]:

| Suite | Result |
|---|---|
| Existing database suite | 48/48; idempotency, order, rollback, upgrade ok; mutants 24/24 killed |
| Analytics | **61/61**: B2-1…B2-16 (`edge-bytes`), C2-1…C2-10 (`rollup-watermark`), the existing `:598` check (B2-17), and the other 34 existing checks |
| Dashboard | 12/12 |
| Frontend | 56/56 |
| Website tracking | 43/43 |
| Exit codes | all 0 |

**Side effects:**
- Step 6 rewrites `analytics-test-results.json`; the result was byte-identical to the patch version [V].
- `analytics-dashboard-fixture.json` (only `last_rollup_at`) and `analytics-client-results.json` (timings) are also rewritten.
  These are run-time records: restore them with `git checkout --`.

**Optional control:** restore the base `0501_analytics.sql` and `analytics-ingest.js` (`git checkout e806ec6 -- <file>`),
keep the new tests, and run step 6.
- Expected: 61 checks, 40 passed, 21 failed (observed [V], in a non-git copy where the existing database suite errors only
  because it reads git history).
- The 5 new checks that pass on the old code (B2-1, 4, 6, 13, 15) only confirm unchanged behaviour.

**Not covered:** the full 52-suite browser regression (not run for C1/B1).

## 3. Hosted TEST verification plan

**Preconditions, each a separate owner approval, none given:**
1. the TEST project (proposed: staging);
2. 0410, then 0501 (the patched version, `8762f0fe…`), applied there through the gated workflow;
3. a deployment method for the receiver (E1 is not approved);
4. any probe function (section 3.3; not to be created now).

All data is synthetic, under `ANALYTICS_ENV=test`. Production is never involved.

**Step 0 (no hosted access).** Repeat §2 with PostgreSQL 17 server programs (`PG_BIN`), and run the receiver checks under
Supabase's local Deno edge runtime. This narrows what the hosted run must show; it does not replace it.

### 3.1 PostgreSQL 17 (TEST project, after the patched 0501 is applied)

| # | Item | Method | Evidence that makes it verified |
|---|---|---|---|
| P1 | Sequence settings | The migration's post-condition runs during the apply; then read-only `pg_sequences` and `pg_get_serial_sequence` queries | Apply log showing 0501 completed; query output: `analytics_events_id_seq` is the column's sequence, cache 1, increment 1, cycle false |
| P2 | Isolation | Read-only `SHOW default_transaction_isolation`; `pg_db_role_setting` for the roles that run ingest and rollup; the `cron.job` rows | Output: read committed, no role or database override. Any other level is reported as a finding, not assumed safe |
| P3 | Advisory-lock wait | Synthetic C2-1 and C2-9 scenarios against TEST (a rollup holds the lock while an ingest through `analytics_ingest()` waits; then the next run) | Wait time ≥ the hold time and < 3 s; `pg_locks` snapshot during the wait; afterwards, for the test day, rolled-up page views = raw page views and no day has an event above its watermark |
| P4 | Concurrent ingest and rollup | Synthetic stress through the receiver (TEST only) while `pg_cron` runs the rollup; then the C2-7 consistency queries | `cron.job_run_details` successes in the window; zero days above their watermark; rolled-up = raw; repeated event ids counted once as `duplicate` |

### 3.2 Receiver outcomes: what counts as evidence

**A `204` answer proves nothing about ingestion.** The receiver answers `204` on every path: accepted, refused, malformed, too
large, kill switch, database error, unexpected error. Each D-test therefore records three things separately:

1. the HTTP outcome;
2. the internal outcome (accepted or rejected, and why);
3. the database outcome.

What the patched code does on each path [V, from `analytics-ingest.js` and `analytics_ingest()`]:

| Request | Database call | `analytics_events` | `analytics_ingest_stats` | Function log line |
|---|---|---|---|---|
| Valid batch, ≤ 8,192 bytes | `analytics_ingest` once | the batch's events inserted | `accepted` +n | none |
| Body > 8,192 bytes as streamed (no or false `Content-Length`) | `analytics_ingest` once, batch `null` | none | `rejected`, reason `bad_batch` +1 | **none** (this path logs nothing) |
| Declared `Content-Length` > 8,192 | none | none | none | `analytics-ingest: too large` |
| Body that fails while being read | none | none | none | `analytics-ingest: unexpected …` |

The ingest-statistics outcome for an over-limit body depends on the database limits.
- `analytics_ingest()` checks the rate and storage limits **before** the batch.
- If a limit refuses the request, the statistics show `rate_limited` with that limit's reason (for example `unknown_10min`, or
  `busy` when the lock wait exceeds 3 s) instead of `bad_batch`.
- Each D-test must therefore confirm beforehand that no limit is near its ceiling. A `rate_limited` result means "not tested",
  not a pass or a fail.

**Isolation of evidence:**
- Every test request carries unique synthetic event ids, so insertion is checked by `event_id`, not by counts.
- Statistics are compared as before/after deltas for `(day, env='test', outcome, reason)`, with no other traffic to the TEST
  receiver during the window.
- Function log lines are read from the TEST project's Edge Function logs [A: availability and retention of these logs].

### 3.3 Deno / Edge Function items

| # | Item | Method | Evidence that makes it verified | Not established in advance |
|---|---|---|---|---|
| D1 | Chunk sizes | A temporary probe function (separate approval; **not to be created now**) reports the byte length of each chunk received, for 1 KB to 1 MB bodies, with and without `Content-Length`, chunked | Table of observed chunk sizes per case | [U] the sizes themselves, which set the "8,192 + one chunk" memory figure |
| D2 | An oversize streamed body, and cancellation | Two separate requests with different event ids; see §3.4 | See §3.4 | See §3.4: server-side cancellation may not be provable on the hosted platform |
| D3 | UTF-8 decoding | The probe (D1) echoes its decoded text, escaped, for the B2-7 byte sequences, a byte-order mark, and a character split across chunks | Echoed strings equal the local B2-7 / B2-11 results | none beyond D1's approval |
| D4 | The 8,192 boundary | Four requests to the real receiver (TEST env), each a valid batch with unique event ids: (a) exactly 8,192 bytes; (b) 8,193 bytes, no `Content-Length`; (c) 20 KB with `Content-Length: 100`; (d) `Content-Length: 9000` | Per request: **HTTP** status recorded (`204` expected for all four, and **not** evidence by itself). **Insertion** by event id: (a) inserted; (b), (c), (d) not inserted. **Ingestion statistics** delta: (a) `accepted` +1; (b) and (c) `rejected/bad_batch` +1 each; (d) no change. **Log:** (d) shows `analytics-ingest: too large`; (a)–(c) show none | [U] whether the platform passes (b) and (c) to the function as streams or buffers them (D1/D2). If a platform error replaces the function's answer, the request is recorded as "not reached" |

### 3.4 D2 procedure (oversize streamed body and cancellation)

**Purpose:**
- Show, on the hosted runtime, that a body larger than 8,192 bytes sent without a usable `Content-Length` is rejected and
  inserts nothing.
- Collect whatever evidence the platform allows about whether the receiver stopped reading it.

**Two requests, two event ids.** Generate two new random synthetic event ids, unique to this test and not used anywhere else:
- **O**, for the oversize request;
- **C**, for the under-limit control.

Each request carries only its own id. Nothing about one request is inferred from the other.

| | Oversize request (id O) | Control request (id C) |
|---|---|---|
| Body | A valid batch containing one event with id O, padded with spaces to **10,485,760 bytes (10 MB)**; the intended total is recorded before sending | The same batch shape containing one event with id C, padded to **4,096 bytes**; size recorded |
| Sending | Chunked, no `Content-Length`, slowly (for example 64 KB per 100 ms), by a client that logs every write | Normal request with its true `Content-Length` |
| Order | Its own window: no other request to the TEST receiver from the "before" snapshot until the "after" snapshot | Its own window, after the oversize window closes |

**Snapshots (read-only queries on TEST), taken for each request separately, immediately before and after it:**
1. `analytics_events` rows with that request's event id. Expected before: 0. O is never checked against C's rows, or the reverse.
2. `analytics_ingest_stats` for today, `env = 'test'`: every outcome and reason row, so the delta covers exactly that request's
   window.
3. The rate-limit headroom for the TEST allowances (`analytics_rate` counters). If a limit could refuse the request, the window
   is not run.
4. The TEST receiver's function log lines for the window [A: availability].

**Reported separately for each request:**

| Dimension | Oversize (O) | Control (C) |
|---|---|---|
| HTTP | Status, and arrival time relative to the first byte sent. **Not evidence of anything else** | Status. **Not evidence of anything else** |
| Internal accept / reject | Rejected as over-limit **only if** its window's statistics delta is exactly `rejected/bad_batch` +1, with no other change. (This path writes no log line.) A `rate_limited` delta, an empty delta, or a platform error means "not determined", not rejected | Accepted only if its window's delta is exactly `accepted` +1 |
| Database insertion | Zero rows with id O after its window. This is judged only from O's own query; C's insertion is **not** evidence about O | Exactly one row with id C after its window |

The control shows only that the batch format is valid, so a `bad_batch` result for O can be attributed to size, not content. It
proves nothing about O's insertion or rejection.

**Bytes-sent and cancellation evidence (oversize request only).** The client records:
- **intended total size:** 10,485,760 bytes;
- **bytes written when the response arrived:** the client's running count at the moment the status line is received;
- **after the response,** the client keeps offering the rest of the body for a fixed period (for example 30 s), and records:
  - whether writes still succeed;
  - how many further bytes are accepted;
  - whether the connection is closed or reset by the far end, and when;
- **final bytes written** and the client's end state (completed, closed by peer, reset, timed out).

**What these observations can and cannot show:**
- An early response alone does **not** prove that the server cancelled the stream. The receiver can answer while the platform
  keeps accepting, or buffering, the rest of the upload.
- Bytes written before the response, and the far end closing or resetting the connection shortly after it, are **consistent
  with** the stream being abandoned somewhere on the server side. They cannot show *where*: in the function's reader, or in a
  gateway or proxy in front of it. Accepted bytes also include data held in network buffers.
- **The unmodified receiver writes nothing about cancellation:** no log line, no database record. With it, **server-side
  cancellation cannot be verified on the hosted platform.** That will be reported as a limitation, not claimed.
- The only stronger evidence would be a separately approved, temporary probe function (D1) that logs the bytes it kept and
  that it called `cancel()`. Even that shows the function cancelled its reader, not that the platform stopped receiving. No
  probe is to be created now.
- Cancellation itself stays verified **locally only** (B2-2, B2-3, B2-8, B2-9, B2-10 and B2-16 assert `cancel()` was called and
  bounded the bytes pulled).

**Result categories for the D2 report:**
1. "Rejected, nothing inserted": O's delta is `bad_batch` +1 and O has no row.
2. "Not reached the function": a platform error, and no statistics change.
3. "Not determined": a `rate_limited` delta, another traffic source in the window, or missing snapshots.

Cancellation is reported as **"not verifiable on the hosted platform"** unless a separately approved probe provides function-side
evidence, and then only as "the function cancelled its reader".

**Verified means:**
- every row above has its evidence captured (run links, query outputs with timestamps, client logs, function log excerpts)
  in one TEST evidence file;
- every outcome is stated in all three dimensions where they apply;
- all data is synthetic;
- production is untouched.

**Cleanup (separate approval):** remove any probe function; unset the TEST kill switch; leave the synthetic data (staging is
treated as forward-only until a rollback procedure is designed).

## 4. Wording that cannot yet be verified against the patch or evidence

- PostgreSQL makes a committing transaction's work visible before it releases its locks, so the next lock holder sees it.
  Standard behaviour, consistent with the local stress test (0 violations); not separately proven. [A]
- Supabase CLI behaviour when 0501 is applied before 0410. [A]
- Supabase platform request buffering, size limits and status codes ahead of the function. [U]
- Availability and retention of Edge Function log lines on the TEST project. [A]
- Transaction isolation used by `pg_cron` and the database API on hosted PostgreSQL 17. [A]
