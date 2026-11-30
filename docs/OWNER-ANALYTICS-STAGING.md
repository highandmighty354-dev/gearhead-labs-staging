# Owner analytics on staging, and the remaining hosted analytics steps

Status, written 2026-11-30. These are **owner steps**. Nothing here has been done yet, and each step is its own decision.
Revision 11 (`.github/hosted-verification/Hosted-TEST-Verification-Procedure-C1-B1-revision-11.md`, SHA-256 `f10b68b3…`)
stays the controlling procedure. This page restates its order; it does not change it.

## 1. What this branch adds

The owner-only analytics dashboard from the main repository (`owner/analytics.html`, `owner/analytics.js`,
`owner/analytics.css`). Once merged, GitHub Pages publishes it at
`https://highandmighty354-dev.github.io/gearhead-labs-staging/owner/analytics.html`. Nothing on the site links to it.

**Who can see data.** Hiding the address is not the protection. Every figure comes from `analytics_dashboard()`,
`analytics_refresh()` and `analytics_billing_metrics()`. Each of them refuses (error 42501) unless the signed-in user is
listed in `public.analytics_owners`. The live staging database was checked read-only on 2026-11-30:

- all nine analytics tables have row-level security forced, and no SELECT for `anon` or `authenticated`;
- those three functions and `analytics_is_owner()` are callable only by `authenticated`, never `anon`. They run as
  security definer with an empty `search_path`, and the three report functions call the owner check;
- `analytics_ingest()` is not callable by either role.

The page uses the public anon key from `supabase-config.js` and the signed-in user's session only. There's no service key.

**Today on staging:** 0 auth users, 0 analytics owners, 0 analytics events. So the page can show "sign in" and
"not authorised" only, until the steps below are done.

## 2. Owner steps to view the dashboard on staging (web UI only)

Revision 11 lists magic-link sign-in as out of its scope (section 8, item 6), so these are separate owner decisions.

1. **Allow the sign-in link back to the staging page.** In the Supabase dashboard, staging project, go to
   Authentication, then URL Configuration. Add the Redirect URL
   `https://highandmighty354-dev.github.io/gearhead-labs-staging/owner/analytics.html`.
2. **Create your staging login.** Go to Authentication, then Users, then Add user, then **Create new user**. Enter your
   email and any strong password; the dashboard never uses passwords. Tick **Auto Confirm User** if it is offered. Prefer
   this to "Invite user": an invite link lands on the project's Site URL, not on this page. The page itself never creates
   accounts: it signs in with `shouldCreateUser: false`, so the user must already exist and be confirmed.
3. **Make that user an analytics owner.** Go to Table Editor, then `analytics_owners`, then Insert row. Set `user_id` to
   your user's ID (copy it from the Users list) and save. This is a database write, so it is yours to make.
4. Open the page, request the sign-in email, follow the link, and set **Data** to **Test**. Staging only ever holds TEST
   data.
   Supabase's built-in email sender allows only a few emails per hour; if no email arrives, wait and try once more.

Until the hosted tests below run, the dashboard shows zeros: staging holds no events yet.

Opening the dashboard, or pressing Refresh, first runs `analytics_refresh()`. This is the owner-only rollup that rebuilds
the aggregate tables (`analytics_sessions`, `analytics_daily`, `analytics_visitors`) from the stored events. It never
changes raw events. The same rollup also runs from `pg_cron` every 15 minutes.

## 3. Remaining hosted analytics steps, in Revision 11's order

Each line is a separate approval. Claude prepares and audits; you change settings, dispatch and approve.

| Step | What | Who | Evidence |
|---|---|---|---|
| A9 (write) | Approve **writing** the probe source (`chunks` and `decode` modes only). Claude writes it in a PR, with tests | You approve; Claude writes | PR review |
| A9 (deploy) | Approve **deploying** the probe as `b1-chunk-probe` on staging; then set the repository variable `HV_PROBE_STATUS=deployed-under-A9` | You | Function list, read back |
| A8 | Open the window: in Edge Functions, then Secrets, add `ANALYTICS_INGEST_ENABLED` = `true` (lowercase, no Return key). Its digest must be `b5bea41b6c623f7c09f1bf24dcae58ebab3c0cdd90ad966bc43a45b44867e12b`. Then set the repository variable `HV_TEST_WINDOW=open-under-A8` | You | Digest screenshot |
| A10 | Dispatch **D1, D3, D4, D2, P3, P4** one at a time, in that order, each approved at `staging-db` | You; Claude audits each run | Run evidence, database, function logs |
| A11 | Close: delete `ANALYTICS_INGEST_ENABLED`; delete the probe (approval); clear `HV_TEST_WINDOW` and `HV_PROBE_STATUS`. Synthetic data is **kept** | You | Secrets list, function list |
| R4 | Dispatch **R2** again (A14 at close), approve | You; Claude pulls the `analytics-ingest: disabled` log | R2 verdict and log |
| A12 | Record the evidence in the main repository and correct `ANALYTICS-IMPLEMENTATION.md` | Claude (PR); you review | PR |

D4's expected result, from Revision 11: four requests, all 204.

| Request | Expected result |
|---|---|
| `B8192` | stored once, `accepted` +1 |
| `B8193` | not stored, `rejected: bad_batch` +1 |
| `BLIE` | not stored, `rejected: bad_batch` +1 |
| `B9000` | not stored, no statistics change, `analytics-ingest: too large` |

Net change: `analytics_events` +1, `bad_batch` +2.

**Expect D4 to show as a failed (red) run even when everything behaves.** The workflow cannot read function logs, so
D4's best verdict is "NOT FULLY PASSED: all four as expected; B9000 function-log evidence unavailable". That exits
with status 2, which GitHub shows as a failure. Claude then reads the staging function log (as for R2) for the
`analytics-ingest: too large` line, and D4 passes only with it. D2 has the same limitation for its O and C windows.
Any other verdict is a real finding.

**Mistakes to avoid when typing secrets on a phone:**

- iOS capitalises the first letter: `True` has digest `3cbc87c7…`, so it is wrong;
- a trailing Return adds a line break: `true` plus a newline has digest `a17fcf0a…`, so it is wrong.

The receiver accepts events only when the value is exactly `true`.

## 4. After Revision 11: production (each a separate, later approval)

0501 on production, the receiver deployed to production, tracking switched on in `analytics-config.js` on the main site,
and the owner steps of section 2 on production. None is prepared or authorised by this page.
