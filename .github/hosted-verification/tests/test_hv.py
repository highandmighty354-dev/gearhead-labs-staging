"""Tests for hv.py. LOCAL ONLY: no network beyond 127.0.0.1, no Supabase contact.

  python3 -m unittest discover -s .github/hosted-verification/tests -v
Integration tests (each suite end to end) need a local PostgreSQL 17 prepared as in README.md ("Local tests") and:
  HV_TEST_PG_URL        postgresql://postgres@127.0.0.1:<port>/postgres  (the runner's user, like hosted 'postgres')
  HV_TEST_PG_ADMIN_URL  postgresql://supabase_admin@127.0.0.1:<port>/postgres (the stand-in receiver's own connection)
Without them the integration tests are skipped (and reported as skipped).
"""
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import hv  # noqa: E402
import standin  # noqa: E402

PG = os.environ.get("HV_TEST_PG_URL")
PG_ADMIN = os.environ.get("HV_TEST_PG_ADMIN_URL")
REF = "npizzzfvbtrlpnxfhqks"
ORIGIN = "https://test-site.example"
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")   # 0501's uuid_re
_run = [int(time.time()) % 10_000_000 * 100]


def next_run_id():
    _run[0] += 1
    return str(_run[0])


def good_env(**over):
    ca = os.path.join(tempfile.mkdtemp(), "ca.pem")
    open(ca, "w").write("x")
    e = {"GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REPOSITORY": hv.STAGING_REPOSITORY, "GITHUB_REF": "refs/heads/main",
         "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123456", "GITHUB_SHA": "a" * 40, "HV_SUITE": "D4",
         "EXPECTED_TEST_REF": REF, "CONFIRM_REF": REF, "ANALYTICS_TEST_ORIGIN": ORIGIN,
         "HV_PROBE_STATUS": "deployed-under-A9", "HV_RECEIVER_STATUS": "deployed-under-A7", "HV_TEST_WINDOW": "open-under-A8",
         "HV_CA_FILE": ca, "HV_OUT": tempfile.mkdtemp(),
         "HV_DB_URL": f"postgresql://postgres.{REF}:s3cr%2Ft@aws-1-us-east-2.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}"}
    e.update(over)
    return e


# ---- R2: stand-ins for the Management API answer (GET /v1/projects/<ref>/secrets). They model the documented
# response shape (see hv.py, "function settings (R2)"): an array of {name, value, updated_at?}, with required string
# name and value fields. These fixtures use user-defined Edge Function secrets; they make no claim about whether
# Supabase-injected SUPABASE_* variables are listed. The value is the lowercase hex SHA-256 digest of the plaintext,
# as Supabase's own Terraform provider reads it (b7a7964: "the value field contains the digest not the actual secret").
# Nothing here contacts api.supabase.com.
TOKEN = "sbp_fc" + "7e1f" * 10 + "TESTONLYTOKEN"


def digest(s):
    return hv.sha256_hex(s.encode("utf-8"))


def secrets_items(drop=(), extra=(), **override):
    """The expected staging configuration plus Supabase's default secrets. override: NAME=plain value (digested),
    or NAME=("raw", value) for a value returned as-is; drop: names to leave out; extra: (name, value) pairs as-is."""
    base = {"SUPABASE_URL": digest(f"https://{REF}.supabase.co"), "SUPABASE_ANON_KEY": digest("anon-key-standin"),
            "SUPABASE_SERVICE_ROLE_KEY": digest("service-role-standin"), "SUPABASE_DB_URL": digest("db-url-standin"),
            "ANALYTICS_ENV": digest("test"), "ANALYTICS_ALLOWED_ORIGINS": digest(ORIGIN)}
    for k, v in override.items():
        base[k] = v[1] if isinstance(v, tuple) else digest(v)
    items = [{"name": k, "value": v, "updated_at": "2026-11-29T14:11:16Z"} for k, v in base.items() if k not in drop]
    return items + [{"name": k, "value": v} for k, v in extra]


def fake_fetch(items=None, status=200, body=None, exc=None, calls=None):
    def f(ref, token):
        if calls is not None:
            calls.append((ref, token))
        if exc is not None:
            raise exc
        b = body if body is not None else json.dumps(secrets_items() if items is None else items).encode()
        return status, b
    return f


class SwitchConfig(unittest.TestCase):
    """R2's function-settings check: names only, digests compared in constant time, fails closed on anything unexpected."""

    def read(self, fetch, token=TOKEN, origin=ORIGIN):
        return hv.read_switch_config(REF, token, origin, hv.Evidence({"suite": "R2"}), fetch)

    def test_success(self):
        calls = []
        rec = self.read(fake_fetch(calls=calls))
        self.assertEqual(calls, [(REF, TOKEN)], "exactly one read, for the staging project")
        self.assertTrue(rec["configuration_as_expected"])
        self.assertTrue(rec["switch_off"])
        self.assertEqual(rec["problems"], [])
        self.assertEqual(rec["analytics_secret_names"], ["ANALYTICS_ALLOWED_ORIGINS", "ANALYTICS_ENV"])
        self.assertEqual(rec["secret_count"], 6)
        self.assertEqual(rec["endpoint"], f"GET https://api.supabase.com/v1/projects/{REF}/secrets")
        self.assertTrue(all(rec["checks"].values()), rec["checks"])
        self.assertEqual(sorted(rec["checks"]), ["ANALYTICS_ADDRESS_SOURCE absent", "ANALYTICS_ALLOWED_ORIGINS digest matches",
                                                 "ANALYTICS_ALLOWED_ORIGINS present", "ANALYTICS_ENV digest matches",
                                                 "ANALYTICS_ENV present", "ANALYTICS_INGEST_ENABLED absent"])

    def test_fixture_matches_the_documented_response(self):
        """The stand-in answer has exactly the documented shape, and each value is sha256(plaintext) in lowercase hex."""
        import hashlib
        items = secrets_items()
        for it in items:
            self.assertEqual(sorted(it), ["name", "updated_at", "value"])
            self.assertIsInstance(it["name"], str)
            self.assertRegex(it["value"], r"^[0-9a-f]{64}$")
        by = {it["name"]: it["value"] for it in items}
        self.assertEqual(by["ANALYTICS_ENV"], hashlib.sha256(b"test").hexdigest())
        self.assertEqual(by["ANALYTICS_ALLOWED_ORIGINS"], hashlib.sha256(ORIGIN.encode()).hexdigest())
        self.assertTrue(any(n.startswith("SUPABASE_") for n in by), "the list includes Supabase's own secrets")

    def test_documented_optional_and_extra_fields(self):
        """updated_at is optional in the schema; a field the runner does not use changes nothing."""
        no_ts = [{"name": x["name"], "value": x["value"]} for x in secrets_items()]
        self.assertTrue(self.read(fake_fetch(items=no_ts))["configuration_as_expected"])
        extra = [{**x, "future_field": 1} for x in secrets_items()]
        self.assertTrue(self.read(fake_fetch(items=extra))["configuration_as_expected"])
        self.assertTrue(self.read(fake_fetch(items=[]))["switch_off"], "an empty project has no switch")
        self.assertFalse(self.read(fake_fetch(items=[]))["configuration_as_expected"], "...but also no ANALYTICS_ENV")

    def test_missing_token(self):
        calls = []
        for tok, msg in (("", "SUPABASE_ACCESS_TOKEN is not set"), (None, "SUPABASE_ACCESS_TOKEN is not set"),
                         ("sbp_ abc", "malformed"), ("sbp_abc\n", "malformed")):
            with self.assertRaisesRegex(hv.Refused, msg):
                self.read(fake_fetch(calls=calls), token=tok)
        self.assertEqual(calls, [], "no request without a usable token")

    def test_production_or_invalid_ref_refused_before_any_request(self):
        calls = []
        for ref in (hv.PRODUCTION_REF, "", "ABC", "../x"):
            with self.assertRaisesRegex(hv.Refused, "invalid or PRODUCTION project"):
                hv.read_switch_config(ref, TOKEN, ORIGIN, hv.Evidence({}), fake_fetch(calls=calls))
        self.assertEqual(calls, [])

    def test_api_failures_fail_closed(self):
        cases = [
            (dict(exc=OSError(f"connect to api.supabase.com failed with {TOKEN}")), r"could not be reached \(OSError\)"),
            (dict(exc=TimeoutError()), r"could not be reached \(TimeoutError\)"),
            (dict(exc=ssl.SSLCertVerificationError("bad cert")), r"could not be reached \(SSLCertVerificationError\)"),
            (dict(status=401), r"refused SUPABASE_ACCESS_TOKEN \(HTTP 401\).*Edge Function Secrets: Read"),
            (dict(status=403), r"refused SUPABASE_ACCESS_TOKEN \(HTTP 403\).*Edge Function Secrets: Read"),
            (dict(status=404), r"answered HTTP 404"),
            (dict(status=302), r"answered HTTP 302"),
            (dict(status=500), r"answered HTTP 500"),
            (dict(status=429), r"answered HTTP 429"),
            (dict(body=b"<html>gateway</html>"), r"not JSON"),
            (dict(body=b"\xff\xfe"), r"not JSON"),
            (dict(body=b'{"secrets": []}'), r"not a list of named secrets"),
            (dict(body=b'["ANALYTICS_ENV"]'), r"not a list of named secrets"),
            (dict(body=b'[{"value": "' + digest("x").encode() + b'"}]'), r"documented schema"),
            (dict(body=b'[{"name": 7, "value": "x"}]'), r"documented schema"),
            (dict(body=b'[{"name": "", "value": "x"}]'), r"documented schema"),
            (dict(items=secrets_items(ANALYTICS_ENV=("raw", None))), r"documented schema"),
            (dict(items=secrets_items(drop=("ANALYTICS_ENV",), extra=[("ANALYTICS_ENV", 7)])), r"documented schema"),
            (dict(items=[{"name": "SUPABASE_URL"}] + secrets_items()), r"documented schema"),
            (dict(body=b"[" + b" " * hv.MGMT_MAX_BYTES + b"]"), r"too large"),
        ]
        for kw, msg in cases:
            with self.subTest(kw=str(kw)[:60]):
                with self.assertRaisesRegex(hv.Refused, msg) as cm:
                    self.read(fake_fetch(**kw))
                self.assertNotIn(TOKEN, str(cm.exception), "the token never appears in a refusal")
                if kw.get("status") not in (401, 403):
                    self.assertIn("cannot be verified OFF", str(cm.exception))

    def test_unexpected_configuration_is_not_as_expected(self):
        enabled = "ANALYTICS_INGEST_ENABLED"
        cases = [
            ("switch set to true", dict(extra=[(enabled, digest("true"))]), "ANALYTICS_INGEST_ENABLED is set", False),
            ("switch set to false", dict(extra=[(enabled, digest("false"))]), "ANALYTICS_INGEST_ENABLED is set", False),
            ("switch set, empty", dict(extra=[(enabled, digest(""))]), "ANALYTICS_INGEST_ENABLED is set", False),
            ("switch, other spelling", dict(extra=[("analytics_ingest_enabled", digest("true"))]), "ANALYTICS_INGEST_ENABLED is set", False),
            ("address source set", dict(extra=[("ANALYTICS_ADDRESS_SOURCE", digest("none"))]), "ANALYTICS_ADDRESS_SOURCE is set", True),
            ("env missing", dict(drop=("ANALYTICS_ENV",)), "ANALYTICS_ENV is not set", True),
            ("env 'Test'", dict(ANALYTICS_ENV="Test"), "ANALYTICS_ENV is not exactly 'test'", True),
            ("env 'test' + newline", dict(ANALYTICS_ENV="test\n"), "ANALYTICS_ENV is not exactly 'test'", True),
            ("env 'live'", dict(ANALYTICS_ENV="live"), "ANALYTICS_ENV is not exactly 'test'", True),
            ("env returned in plain text", dict(ANALYTICS_ENV=("raw", "test")), "did not return a SHA-256 digest for ANALYTICS_ENV", True),
            ("env digest upper-case", dict(ANALYTICS_ENV=("raw", digest("test").upper())), "did not return a SHA-256 digest", True),
            ("env digest truncated", dict(ANALYTICS_ENV=("raw", digest("test")[:63])), "did not return a SHA-256 digest", True),
            ("origins missing", dict(drop=("ANALYTICS_ALLOWED_ORIGINS",)), "ANALYTICS_ALLOWED_ORIGINS is not set", True),
            ("origins with slash", dict(ANALYTICS_ALLOWED_ORIGINS=ORIGIN + "/"), "ANALYTICS_ALLOWED_ORIGINS is not exactly", True),
            ("origins other site", dict(ANALYTICS_ALLOWED_ORIGINS="https://other.example"), "ANALYTICS_ALLOWED_ORIGINS is not exactly", True),
            ("unknown analytics name", dict(extra=[("ANALYTICS_DEBUG", digest("1"))]), "unexpected analytics setting names: ANALYTICS_DEBUG", True),
            ("name in other case", dict(extra=[("analytics_env", digest("test"))]), "unexpected analytics setting names: analytics_env", True),
            ("duplicate name", dict(extra=[("ANALYTICS_ENV", digest("live"))]), "duplicate setting names: ANALYTICS_ENV", True),
        ]
        for label, kw, msg, switch_off in cases:
            with self.subTest(label):
                rec = self.read(fake_fetch(items=secrets_items(**kw)))
                self.assertFalse(rec["configuration_as_expected"])
                self.assertEqual(rec["switch_off"], switch_off)
                self.assertTrue(any(msg in p for p in rec["problems"]), rec["problems"])

    def test_values_never_recorded_and_registered_as_never_write(self):
        items = secrets_items(extra=[("ANALYTICS_INGEST_ENABLED", digest("true"))])
        ev = hv.Evidence({"suite": "R2"})
        rec = hv.read_switch_config(REF, TOKEN, ORIGIN, ev, fake_fetch(items=items))
        ev.doc["results"] = {"R2": {"switch_check_before": rec}}
        text = json.dumps(ev.doc) + json.dumps(ev.client)
        for it in items:
            self.assertNotIn(it["value"], text, f"value of {it['name']} recorded")
            self.assertIn(it["value"], ev.never_write)
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("SUPABASE_SERVICE_ROLE_KEY", text, "only ANALYTICS_* names are recorded")
        self.assertIs(rec["values_recorded"], False)
        d = tempfile.mkdtemp()
        ev.write(d, forbidden=[TOKEN])                       # clean evidence is written
        ev.doc["leak"] = items[0]["value"]
        with self.assertRaisesRegex(hv.Refused, "secret value"):
            ev.write(tempfile.mkdtemp())
        ev.doc["leak"] = "x " + TOKEN
        with self.assertRaisesRegex(hv.Refused, "secret value"):
            ev.write(tempfile.mkdtemp(), forbidden=[TOKEN])
        short = hv.Evidence({})
        short.forbid(["test", None, 7, "x" * 11])
        self.assertEqual(short.never_write, [], "short or non-string values are not registered (no false refusals)")

    def test_mgmt_fetch_request_shape(self):
        import http.client
        seen = {}

        class FakeConn:
            def __init__(self, host, port, timeout=None, context=None):
                seen.update(host=host, port=port, timeout=timeout, context=context)

            def request(self, method, path, headers=None):
                seen.update(method=method, path=path, headers=headers)

            def getresponse(self):
                class R:
                    status = 200

                    def read(self, n):
                        seen["read_limit"] = n
                        return b"[]"
                return R()

            def close(self):
                seen["closed"] = True

        orig = http.client.HTTPSConnection
        http.client.HTTPSConnection = FakeConn
        try:
            self.assertEqual(hv.mgmt_fetch(REF, TOKEN), (200, b"[]"))
            with self.assertRaisesRegex(hv.Refused, "PRODUCTION"):
                hv.mgmt_fetch(hv.PRODUCTION_REF, TOKEN)
        finally:
            http.client.HTTPSConnection = orig
        self.assertEqual((seen["host"], seen["port"]), ("api.supabase.com", 443))
        self.assertEqual((seen["method"], seen["path"]), ("GET", f"/v1/projects/{REF}/secrets"))
        self.assertEqual(seen["headers"]["Authorization"], "Bearer " + TOKEN)
        self.assertEqual(seen["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(seen["context"].check_hostname)
        self.assertGreaterEqual(seen["context"].minimum_version, ssl.TLSVersion.TLSv1_2)
        self.assertEqual(seen["read_limit"], hv.MGMT_MAX_BYTES + 1)
        self.assertTrue(seen["closed"])

    def test_r2_prerequisites_and_ids(self):
        self.assertEqual(hv.check_prerequisites("R2", {"HV_RECEIVER_STATUS": "deployed-under-A7"}), ["HV_RECEIVER_STATUS"])
        for env, msg in (({}, "HV_RECEIVER_STATUS"), ({"HV_RECEIVER_STATUS": "deployed"}, "HV_RECEIVER_STATUS"),
                         ({"HV_RECEIVER_STATUS": "deployed-under-A7", "HV_TEST_WINDOW": "open-under-A8"}, "switch is OFF.*HV_TEST_WINDOW"),
                         ({"HV_RECEIVER_STATUS": "deployed-under-A7", "HV_TEST_WINDOW": "closed"}, "HV_TEST_WINDOW is set")):
            with self.assertRaisesRegex(hv.Refused, msg):
                hv.check_prerequisites("R2", env)
        i = hv.Ids("R2", 46226597870)
        u = i.make("event", 1)
        self.assertRegex(u, UUID_RE)
        self.assertTrue(u.startswith("0a000000-00a2-4001-8000-"), u)
        self.assertTrue(u.endswith(f"{46226597870:012x}"))
        self.assertNotIn("00a2", [c for s, c in hv.SUITE_CODE.items() if s != "R2"], "R2's code is its own")


class Unit(unittest.TestCase):
    def test_ref_checks(self):
        self.assertEqual(hv.check_ref(REF, REF), REF)
        for exp, typed, msg in [("", REF, "not set"), ("ABC", "ABC", "20-character"), (hv.PRODUCTION_REF, hv.PRODUCTION_REF, "PRODUCTION"),
                                (REF, hv.PRODUCTION_REF, "PRODUCTION"), (REF, "a" * 20, "does not match"), (REF, "", "does not match")]:
            with self.assertRaisesRegex(hv.Refused, msg):
                hv.check_ref(exp, typed)

    def test_origin_checks(self):
        self.assertEqual(hv.check_origin("https://staging.example.org", REF), "https://staging.example.org")
        self.assertEqual(hv.check_origin("https://highandmighty354-dev.github.io", REF), "https://highandmighty354-dev.github.io")
        self.assertEqual(hv.check_origin("https://a.example:8443", REF), "https://a.example:8443")
        bad = {"": "not set", "http://a.example": "bare https", "https://a.example/": "bare https", "https://a.example/x": "bare https",
               "https://A.example": "bare https", "https://localhost": "bare https", "https://www.gearhead-labs.com": "PRODUCTION",
               "https://gearhead-labs.com": "PRODUCTION", "https://x.gearhead-labs.com": "PRODUCTION",
               f"https://{REF}.supabase.co": "Supabase", f"https://{hv.PRODUCTION_REF}.example": "PRODUCTION",
               "https://a.example:99999": "invalid port", "https://a.example, https://b.example": "bare https"}
        for o, msg in bad.items():
            with self.assertRaisesRegex(hv.Refused, msg, msg=o):
                hv.check_origin(o, REF)

    def test_prerequisites(self):
        full = {k: v for k, v in hv.PREREQUISITES.items()}
        self.assertEqual(hv.check_prerequisites("P1-P2", {}), [])
        for s in ("D1", "D3"):
            self.assertEqual(hv.check_prerequisites(s, full), ["HV_PROBE_STATUS"])
            for bad in ({}, {"HV_PROBE_STATUS": "deployed"}, {"HV_PROBE_STATUS": "deployed-under-A9 "}):
                with self.assertRaisesRegex(hv.Refused, "A9"):
                    hv.check_prerequisites(s, bad)
        for s in ("D4", "D2", "P3", "P4"):
            hv.check_prerequisites(s, full)
            with self.assertRaisesRegex(hv.Refused, "HV_RECEIVER_STATUS"):
                hv.check_prerequisites(s, {"HV_TEST_WINDOW": "open-under-A8"})
            with self.assertRaisesRegex(hv.Refused, "HV_TEST_WINDOW"):
                hv.check_prerequisites(s, {"HV_RECEIVER_STATUS": "deployed-under-A7"})
            with self.assertRaisesRegex(hv.Refused, "HV_RECEIVER_STATUS"):
                hv.check_prerequisites(s, {"HV_PROBE_STATUS": "deployed-under-A9"})

    def test_db_url_checks(self):
        ca = "/tmp/x/ca.pem"
        good = f"postgresql://postgres.{REF}:pw@aws-1-us-east-2.pooler.supabase.com:5432/postgres?sslmode=verify-full&sslrootcert={ca}"
        hv.check_db_url(good, REF, ca)
        bad = {"": "secret STAGING_DB_PASSWORD", good.replace(REF, hv.PRODUCTION_REF): "PRODUCTION",
               good.replace(REF, "b" * 20): "not for the verified", good.replace("verify-full", "require"): "verify-full",
               good.replace(f"&sslrootcert={ca}", ""): "verify-full", good + "&sslmode=disable": "verify-full",
               good.replace("aws-1-us-east-2.pooler.supabase.com", "evil.example"): "Session pooler",
               good.replace(f"sslrootcert={ca}", "sslrootcert=/tmp/other.pem"): "verify-full"}
        for u, msg in bad.items():
            with self.assertRaisesRegex(hv.Refused, msg, msg=u):
                hv.check_db_url(u, REF, ca)

    def test_context_checks(self):
        base = good_env()
        hv.check_context(base)
        for k, v, msg in [("GITHUB_EVENT_NAME", "push", "Run workflow"), ("GITHUB_EVENT_NAME", "schedule", "Run workflow"),
                          ("GITHUB_REF", "refs/heads/feature", "main"), ("GITHUB_RUN_ATTEMPT", "2", "re-run"),
                          ("HV_SUITE", "all", "suite"), ("HV_SUITE", "", "suite"), ("GITHUB_REPOSITORY", "x/y", "staging repository")]:
            with self.assertRaisesRegex(hv.Refused, msg):
                hv.check_context({**base, k: v})

    def test_ids(self):
        ids = hv.Ids("D4", "46120704519")
        a, b = ids.make("event", 1), ids.make("event", 2)
        self.assertNotEqual(a, b)
        for u in (a, b, ids.make("vid", 1), ids.make("sid", 4095), ids.random_event(), ids.random_event()):
            self.assertRegex(u, UUID_RE)
            self.assertTrue(u.startswith("0a000000-"))
        self.assertTrue(a.endswith(f"-{46120704519:012x}"))
        self.assertNotEqual(hv.Ids("P3", "46120704519").make("event", 1), a, "suite code keeps suites apart")
        self.assertNotEqual(hv.Ids("D4", "46120704520").make("event", 1), a, "the run id keeps runs apart")
        with self.assertRaises(hv.Refused):
            hv.Ids("D4", str(16 ** 12))

    def test_batch_sizes(self):
        ids = hv.Ids("D4", "7")
        e = hv.event(ids.make("event", 1), ids.make("vid", 1), ids.make("sid", 1), 0, "hosted-verification/d4", ids.make("pv", 1))
        for n in (4096, 8192, 8193, 9000, 20480, 10485760):
            b = hv.batch_bytes([e], n)
            self.assertEqual(len(b), n)
            o = json.loads(b)
            self.assertEqual(o["env"], "test")
            self.assertEqual(o["events"][0]["event_id"], e["event_id"])
        self.assertRegex(e["ts_client"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$")
        self.assertRegex(e["page"], r"^[a-z0-9:_./-]+$")

    def test_p4_plan(self):
        plan = hv.p4_plan(hv.Ids("P4", "9"))
        sent = sum(len(b["events"]) for b in plan)
        rep = sum(len(b["events"]) for b in plan if b["repeat_of"] is not None)
        uniq = {e["event_id"] for b in plan for e in b["events"]}
        self.assertLessEqual(sent, 250)
        self.assertEqual(sent, 250)
        self.assertGreater(rep, 0)
        self.assertEqual(len(uniq), sent - rep)
        self.assertLess(60.0 / (hv.P4_DURATION_S / len(plan)), 100)
        for b in plan:
            self.assertLessEqual(len(hv.batch_bytes(b["events"])), hv.MAX_BYTES)
            if b["repeat_of"] is not None:
                self.assertLess(b["repeat_of"], b["index"])

    def test_d3_expected_matches_node(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available")
        ctx = hv.Ctx("D3", "11", ORIGIN, None, hv.Evidence({}))
        cases = hv.d3_cases(ctx)
        self.assertEqual(len(cases), 8)
        script = ("const cs=JSON.parse(require('fs').readFileSync(0,'utf8'));"
                  "console.log(JSON.stringify(cs.map(b=>[...new TextDecoder('utf-8').decode(new Uint8Array(b))].map(c=>c.codePointAt(0)))))")
        out = subprocess.run([node, "-e", script], input=json.dumps([list(c["bytes"]) for c in cases]), capture_output=True, text=True,
                             check=True).stdout
        node_cps = json.loads(out)
        for c, n in zip(cases, node_cps):
            self.assertEqual(c["expected"], n, c["case"])
            self.assertEqual(hv.local_decode(c["bytes"]), n, c["case"])
        fx = json.load(open(os.path.join(os.path.dirname(HERE), "d3-expected.json")))
        self.assertEqual([c["id"] for c in fx["cases"]], ["B2-7-fffe", "B2-7-8041", "B2-7-e282", "B2-7-c0af", "B2-7-eda080", "B2-7-bom"])

    def test_scrub(self):
        hv.scrub_check(json.dumps({"version": "PostgreSQL 17.6 on aarch64-unknown-linux-gnu, compiled by gcc (GCC) 13.2.0, 64-bit",
                                   "at": "2026-11-28T07:30:46.123Z", "id": "0a000000-00d4-4001-8000-000abcdef012",
                                   "schedule": "*/15 * * * *", "notAfter": "Feb 10 12:00:00 2027 GMT"}))
        for bad in ["postgresql://x", "sslrootcert=/a", "the password is", "SUPABASE_SERVICE_ROLE_KEY", "eyJhbGciOiJIUzI1NiJ9",
                    "client 198.51.100.7 connected", "addr 2001:db8:0:0:1:2:3:4", "sb_secret_abc"]:
            with self.assertRaises(hv.Refused, msg=bad):
                hv.scrub_check(json.dumps({"x": bad}))
        with self.assertRaises(hv.Refused):
            hv.scrub_check("abc s3cr/t xyz", ["s3cr/t"])

    def test_dechunk(self):
        self.assertEqual(hv.dechunk(b"3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n"), b"abcde")
        self.assertIsNone(hv.dechunk(b"zz\r\n"))

    def test_no_direct_analytics_writes_in_runner(self):
        src = open(os.path.join(os.path.dirname(HERE), "hv.py")).read()
        self.assertNotRegex(src, r"\b(INSERT\s+INTO|UPDATE\s+public\.|DELETE\s+FROM|TRUNCATE)\b")
        self.assertNotRegex(src, r'\("(?i:apikey|authorization)"', "no API key or Authorization header is ever sent")
        self.assertNotRegex(src, r'(environ|env)(\.get)?[\(\[]"[A-Z_]*KEY', "no key is read from the environment")
        writes = re.findall(r"\.write\(\"(SELECT [^\"]+)\"", src)
        self.assertEqual(sorted(set(writes)), ["SELECT public.analytics_rollup_pending()"])
        self.assertEqual(len(re.findall(r'"SELECT public\.analytics_rollup\(%s::date\)"', src)), 1, "P3's one rollup call")

    P3_GOOD = {"waiters": 1, "identified": True, "interval_reliable": True, "continuous": True, "wait_lower": 1.51,
               "wait_upper": 1.56, "snapshot_ok": True, "hold_outcome": "held", "a_hold_upper": 1.62, "l1_above_watermark": True,
               "next_run_reopened_today": True, "consistency_ok": True, "l1_accepted_once": True}

    def test_p3_rev11_pass_when_all_conditions_met(self):
        v, checks = hv.p3_verdict(dict(self.P3_GOOD))
        self.assertEqual(v, "PASS")
        self.assertEqual(len(checks), 9)
        self.assertTrue(all(checks.values()))

    def test_p3_rev11_fail_when_any_mandatory_condition_fails(self):
        cases = {"continuous": (False, "same_ingest_waiting_continuously"), "wait_lower": (1.49, "wait_at_least_1_5s"),
                 "snapshot_ok": (False, "pg_locks_snapshot_a_holds_ingest_waits"),
                 "l1_above_watermark": (False, "l1_id_above_watermark"), "next_run_reopened_today": (False, "next_run_reopened_today"),
                 "consistency_ok": (False, "rollup_consistency"), "l1_accepted_once": (False, "l1_accepted_once_http_204")}
        for key, (bad, check) in cases.items():
            v, checks = hv.p3_verdict({**self.P3_GOOD, key: bad})
            self.assertEqual(v, "FAIL: " + check, key)
            self.assertFalse(checks[check])

    def test_p3_rev11_no_pass_when_session_a_hold_reaches_3s(self):
        for hold in (3.0, 3.01, 4.2):
            v, checks = hv.p3_verdict({**self.P3_GOOD, "a_hold_upper": hold})
            self.assertEqual(v, "FAIL: session_a_total_hold_under_3s", hold)
        self.assertEqual(hv.p3_verdict({**self.P3_GOOD, "a_hold_upper": 2.999})[0], "PASS")

    def test_p3_rev11_no_pass_when_ingest_wait_reaches_3s(self):
        for up in (3.0, 3.2):
            v, _ = hv.p3_verdict({**self.P3_GOOD, "wait_lower": 2.9, "wait_upper": up, "a_hold_upper": 2.95})
            self.assertEqual(v, "FAIL: wait_under_3s", up)
        self.assertEqual(hv.p3_verdict({**self.P3_GOOD, "wait_lower": 1.5})[0], "PASS", "exactly 1.5 s observed is enough")

    def test_p3_rev11_inconclusive_cases(self):
        cases = {"no waiter": ({"waiters": 0}, "not observed waiting"), "competing": ({"waiters": 2}, "more than one session"),
                 "not identified": ({"identified": False}, "could not be identified"),
                 "late": ({"hold_outcome": "no identified waiter seen in time"}, "arrived too late"),
                 "unreliable interval": ({"interval_reliable": False}, "could not be established reliably")}
        for name, (over, text) in cases.items():
            v, checks = hv.p3_verdict({**self.P3_GOOD, **over})
            self.assertTrue(v.startswith("INCONCLUSIVE: ") and text in v, (name, v))
            self.assertEqual(checks, {})
        # INCONCLUSIVE is decided before the pass checks: an unreliable interval is never turned into PASS or FAIL
        self.assertTrue(hv.p3_verdict({**self.P3_GOOD, "interval_reliable": False, "wait_lower": 9})[0].startswith("INCONCLUSIVE"))

    def test_p3_no_revision_10_hold_comparison_left(self):
        src = open(os.path.join(os.path.dirname(HERE), "hv.py")).read()
        self.assertNotIn("p3_wait_vs_hold", src)
        self.assertNotIn("UNRESOLVED", src)

    def test_tls_verification_refuses_untrusted_certificate(self):
        d = tempfile.mkdtemp()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{d}/k.pem", "-out", f"{d}/c.pem",
                        "-days", "1", "-subj", "/CN=localhost"], check=True, capture_output=True)
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(f"{d}/c.pem", f"{d}/k.pem")
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        got = []

        def serve():
            s, _ = srv.accept()
            try:
                t = sctx.wrap_socket(s, server_side=True)
                got.append(t.recv(100))
            except (ssl.SSLError, OSError):
                got.append(None)
        threading.Thread(target=serve, daemon=True).start()
        t = hv.Target.for_ref(REF)
        t.host, t.port = "localhost", srv.getsockname()[1]
        ev = hv.Evidence({})
        rec = hv.http_request(t, ev, "tls-test", "POST", "/functions/v1/analytics-ingest", [], b"x")
        self.assertIsNone(rec["status"])
        self.assertIn("TLS failed", rec["error"])
        time.sleep(0.2)
        self.assertNotIn(b"POST", b"".join(x or b"" for x in got), "no HTTP bytes reach a server whose certificate is not trusted")

    def test_target_is_fixed_to_the_test_project(self):
        t = hv.Target.for_ref(REF)
        self.assertEqual((t.scheme, t.host, t.port), ("https", f"{REF}.supabase.co", 443))
        self.assertEqual(t.receiver_path(), "/functions/v1/analytics-ingest")
        self.assertEqual(t.probe_path(), "/functions/v1/b1-chunk-probe")
        self.assertTrue(t.tls_context.check_hostname)
        self.assertEqual(t.tls_context.verify_mode, ssl.CERT_REQUIRED)


class MainRefusals(unittest.TestCase):
    """main() refuses before any database connection or HTTP request; evidence still records the refusal."""

    def setUp(self):
        self.calls = []
        self.orig_connect, self.orig_http, self.orig_mgmt = hv.connect, hv.http_request, hv.mgmt_fetch
        hv.connect = lambda *a, **k: self.calls.append("db") or (_ for _ in ()).throw(AssertionError("connected"))
        hv.http_request = lambda *a, **k: self.calls.append("http") or (_ for _ in ()).throw(AssertionError("sent"))
        hv.mgmt_fetch = lambda *a, **k: self.calls.append("mgmt") or (_ for _ in ()).throw(AssertionError("management api"))

    def tearDown(self):
        hv.connect, hv.http_request, hv.mgmt_fetch = self.orig_connect, self.orig_http, self.orig_mgmt

    def refused(self, env, pattern):
        code = hv.main(env)
        self.assertEqual(code, 1)
        self.assertEqual(self.calls, [], "nothing contacted")
        files = os.listdir(env["HV_OUT"])
        ev = json.load(open(os.path.join(env["HV_OUT"], [f for f in files if f.endswith(".json")][0])))
        self.assertRegex(ev["verdict"], "^REFUSED: .*" + pattern)
        for f in files:
            txt = open(os.path.join(env["HV_OUT"], f)).read()
            self.assertNotIn("s3cr", txt)
            self.assertNotIn("postgresql://", txt)
            self.assertNotIn(TOKEN, txt)

    def test_wrong_project(self):
        self.refused(good_env(CONFIRM_REF="a" * 20), "does not match")

    def test_production_ref(self):
        self.refused(good_env(CONFIRM_REF=hv.PRODUCTION_REF), "PRODUCTION")
        self.refused(good_env(EXPECTED_TEST_REF=hv.PRODUCTION_REF, CONFIRM_REF=hv.PRODUCTION_REF), "PRODUCTION")

    def test_wrong_branch(self):
        self.refused(good_env(GITHUB_REF="refs/heads/a4-hosted-verification"), "main")

    def test_rerun(self):
        self.refused(good_env(GITHUB_RUN_ATTEMPT="2"), "re-run")

    def test_not_manual(self):
        for e in ("push", "pull_request", "schedule", "deployment"):
            self.refused(good_env(GITHUB_EVENT_NAME=e), "Run workflow")

    def test_missing_origin(self):
        self.refused(good_env(ANALYTICS_TEST_ORIGIN=""), "ANALYTICS_TEST_ORIGIN is not set")
        self.refused(good_env(ANALYTICS_TEST_ORIGIN="https://www.gearhead-labs.com"), "PRODUCTION website")

    def test_missing_secret(self):
        self.refused(good_env(HV_DB_URL=""), "STAGING_DB_PASSWORD")
        self.refused(good_env(HV_CA_FILE="/nonexistent/ca.pem"), "root certificate")

    def test_absent_receiver_and_probe_prerequisites(self):
        for s in ("D4", "D2", "P3", "P4"):
            self.refused(good_env(HV_SUITE=s, HV_RECEIVER_STATUS=""), "HV_RECEIVER_STATUS")
            self.refused(good_env(HV_SUITE=s, HV_TEST_WINDOW=""), "HV_TEST_WINDOW")
        for s in ("D1", "D3"):
            self.refused(good_env(HV_SUITE=s, HV_PROBE_STATUS=""), "HV_PROBE_STATUS")

    def test_unknown_suite(self):
        self.refused(good_env(HV_SUITE="ALL"), "suite")

    def test_r2_refusals_before_any_contact(self):
        r2 = dict(HV_SUITE="R2", HV_TEST_WINDOW="", SUPABASE_ACCESS_TOKEN=TOKEN)
        self.refused(good_env(**{**r2, "SUPABASE_ACCESS_TOKEN": ""}), "SUPABASE_ACCESS_TOKEN is not set")
        self.refused(good_env(**{k: v for k, v in r2.items() if k != "SUPABASE_ACCESS_TOKEN"}), "SUPABASE_ACCESS_TOKEN is not set")
        self.refused(good_env(**{**r2, "HV_TEST_WINDOW": "open-under-A8"}), "switch is OFF.*HV_TEST_WINDOW")
        self.refused(good_env(**{**r2, "HV_RECEIVER_STATUS": ""}), "HV_RECEIVER_STATUS")
        self.refused(good_env(**{**r2, "ANALYTICS_TEST_ORIGIN": ""}), "ANALYTICS_TEST_ORIGIN is not set")
        self.refused(good_env(**{**r2, "CONFIRM_REF": hv.PRODUCTION_REF}), "PRODUCTION")
        self.refused(good_env(**{**r2, "HV_DB_URL": ""}), "STAGING_DB_PASSWORD")   # token present: still never written

    def test_token_ignored_by_other_suites(self):
        """A token in the environment changes nothing for D4: its refusal is the same, and the token is not written."""
        self.refused(good_env(HV_SUITE="D4", HV_TEST_WINDOW="", SUPABASE_ACCESS_TOKEN=TOKEN), "HV_TEST_WINDOW")


class R2MainOutput(unittest.TestCase):
    """main() for R2 up to the settings check, with stdout/stderr captured: what reaches the workflow log and the uploaded
    evidence never contains a secret value or the token, and nothing is sent to the receiver. No database needed."""

    PLAIN_SECRET = "sb_secret_" + "Q9x" * 14            # a plaintext value, as a (wrong) API might return it

    def setUp(self):
        saved = {k: getattr(hv, k) for k in ("connect", "assert_tls", "run_suite", "mgmt_fetch", "http_request")}
        self.addCleanup(lambda: [setattr(hv, k, v) for k, v in saved.items()])
        self.sent = []
        hv.connect = lambda *a, **k: object()
        hv.assert_tls = lambda *a, **k: None
        hv.run_suite = lambda ctx: hv.suite_r2(ctx)             # identity checks need a database; the gate comes first
        hv.http_request = lambda *a, **k: self.sent.append(a) or (_ for _ in ()).throw(AssertionError("sent"))

    def run_main(self, fetch):
        import contextlib
        import io
        hv.mgmt_fetch = fetch
        env = good_env(HV_SUITE="R2", HV_TEST_WINDOW="", SUPABASE_ACCESS_TOKEN=TOKEN)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = hv.main(env)
        files = {}
        for f in os.listdir(env["HV_OUT"]):
            with open(os.path.join(env["HV_OUT"], f)) as fh:
                files[f] = fh.read()
        self.assertTrue(any(f.endswith(".json") for f in files), "evidence is still written after a refusal")
        return code, out.getvalue() + err.getvalue(), files

    def assert_nothing_leaked(self, items, printed, files):
        values = [x["value"] for x in items if isinstance(x.get("value"), str)]
        for blob in [printed] + list(files.values()):
            self.assertNotIn(TOKEN, blob)
            for v in values:
                self.assertNotIn(v, blob)
        self.assertEqual(self.sent, [], "no request to the receiver")

    def test_switch_set_refused_without_leak(self):
        items = secrets_items(extra=[("ANALYTICS_INGEST_ENABLED", digest("true"))])
        code, printed, files = self.run_main(fake_fetch(items=items))
        self.assertEqual(code, 1)
        self.assertIn("HARD FAIL: the receiver's switch-off configuration was not confirmed before the request", printed)
        self.assertIn("ANALYTICS_INGEST_ENABLED is set", printed)
        ev = json.loads([t for f, t in files.items() if f.endswith(".json")][0])
        self.assertTrue(ev["verdict"].startswith("REFUSED: "))
        self.assertEqual(ev["results"]["R2"]["switch_check_before"]["analytics_secret_names"],
                         ["ANALYTICS_ALLOWED_ORIGINS", "ANALYTICS_ENV", "ANALYTICS_INGEST_ENABLED"])
        self.assert_nothing_leaked(items, printed, files)

    def test_plaintext_answer_is_refused_and_never_written(self):
        """If the API ever returned plaintext instead of digests: refused (not a digest), and no value reaches log or evidence."""
        items = [{"name": "SUPABASE_SERVICE_ROLE_KEY", "value": self.PLAIN_SECRET}, {"name": "ANALYTICS_ENV", "value": "test"},
                 {"name": "ANALYTICS_ALLOWED_ORIGINS", "value": digest(ORIGIN)}]
        code, printed, files = self.run_main(fake_fetch(items=items))
        self.assertEqual(code, 1)
        self.assertIn("did not return a SHA-256 digest for ANALYTICS_ENV", printed)
        self.assert_nothing_leaked(items[:1], printed, files)
        self.assertNotIn(self.PLAIN_SECRET[10:], printed + "".join(files.values()))

    def test_api_error_text_never_printed(self):
        items = secrets_items()
        boom = RuntimeError(f"upstream said {TOKEN} {items[0]['value']} {self.PLAIN_SECRET}")
        code, printed, files = self.run_main(fake_fetch(exc=boom))
        self.assertEqual(code, 1)
        self.assertIn("could not be reached (RuntimeError)", printed)
        self.assert_nothing_leaked(items, printed, files)
        self.assertNotIn(self.PLAIN_SECRET, printed + "".join(files.values()))

    def test_unreadable_body_never_printed(self):
        body = ('{"oops": "' + self.PLAIN_SECRET + '"').encode()
        code, printed, files = self.run_main(fake_fetch(body=body))
        self.assertEqual(code, 1)
        self.assertIn("not JSON", printed)
        self.assertNotIn(self.PLAIN_SECRET, printed + "".join(files.values()))


class ProbeVerdicts(unittest.TestCase):
    """Regression tests (PR #5 audit): a refused D3 decode and a D1 platform rejection are never PASS. No database needed."""

    def run_probe_suite(self, suite, **standin_kw):
        st = standin.StandIn(origin=ORIGIN, **standin_kw)
        self.addCleanup(st.close)
        ev = hv.Evidence({"suite": suite, "run_id": "1"})
        ctx = hv.Ctx(suite, next_run_id(), ORIGIN, hv.Target("http", "127.0.0.1", st.port), ev)
        return hv.run_suite(ctx), ev

    def test_d3_accepted_decode_still_passes(self):
        v, ev = self.run_probe_suite("D3")
        self.assertEqual(v, "PASS")

    def test_d3_refused_decode_with_matching_code_points_is_not_pass(self):
        v, ev = self.run_probe_suite("D3", probe_refuse_decode=True)
        cases = ev.doc["results"]["D3"]["cases"]
        refused = [c["case"] for c in cases if c["outcome"] == "refused"]
        self.assertTrue(refused)
        self.assertTrue(all(c["observed_sha256"] == c["expected_sha256"] for c in cases), "code points still match")
        self.assertTrue(all(not c["equal_byte_for_byte"] for c in cases if c["outcome"] == "refused"))
        self.assertNotEqual(v, "PASS")
        self.assertEqual(v, "INCONCLUSIVE: decode refused for " + ", ".join(refused))
        self.assertTrue(any("open decision in Revision 10" in x for x in ev.doc["inconclusive"]))

    def test_d3_refused_exit_status_is_not_pass(self):
        orig = hv.run_suite
        hv.run_suite = lambda ctx: "INCONCLUSIVE: decode refused for B2-7-fffe"
        self.addCleanup(setattr, hv, "run_suite", orig)
        orig_connect, orig_assert = hv.connect, hv.assert_tls
        hv.connect, hv.assert_tls = (lambda *a, **k: None), (lambda *a, **k: None)
        self.addCleanup(setattr, hv, "connect", orig_connect)
        self.addCleanup(setattr, hv, "assert_tls", orig_assert)
        self.assertEqual(hv.main(good_env(HV_SUITE="D3")), 2, "a non-PASS verdict exits 2, so the run shows failed")

    def test_d1_platform_rejection_is_inconclusive(self):
        v, ev = self.run_probe_suite("D1", probe_reject_over=65536)
        cases = ev.doc["results"]["D1"]["cases"]
        rejected = [c["case"] for c in cases if c.get("platform_rejection_or_error")]
        self.assertEqual(rejected, ["D1-1048576-content-length", "D1-1048576-chunked", "D1-1048576-slow-chunked"])
        self.assertTrue(all(c["status"] == 413 and "chunks" not in c for c in cases if c["case"] in rejected))
        self.assertEqual(len([c for c in cases if "chunks" in c]), 12, "the other observations are kept")
        self.assertNotIn("PASS", v)
        self.assertEqual(v, "INCONCLUSIVE: chunk sizes not observed for " + ", ".join(rejected))
        self.assertTrue(any("not observed" in x for x in ev.doc["inconclusive"]))

    def test_d1_clean_run_returns_exact_pass(self):
        v, ev = self.run_probe_suite("D1")
        self.assertEqual(v, "PASS", "exactly PASS, the only verdict main() treats as success")
        cases = ev.doc["results"]["D1"]["cases"]
        self.assertEqual(len(cases), 15)
        self.assertTrue(all("chunks" in c and c["total_equals_sent"] for c in cases), "every observation kept")
        self.assertIsNotNone(ev.doc["results"]["D1"]["largest_chunk_delivered_for_bodies_over_8192"])
        self.assertEqual(ev.doc["inconclusive"], [])

    def _main_with_real_d1(self, **standin_kw):
        """main() with every safeguard as usual; only the network target is swapped for the local stand-in and the
        database identity step is skipped (D1 does not use the database). The real D1 logic decides the verdict."""
        st = standin.StandIn(origin=ORIGIN, **standin_kw)
        self.addCleanup(st.close)
        orig = (hv.run_suite, hv.connect, hv.assert_tls)

        def run_suite(ctx):
            ctx.target, ctx.db = hv.Target("http", "127.0.0.1", st.port), None
            return orig[0](ctx)
        hv.run_suite, hv.connect, hv.assert_tls = run_suite, (lambda *a, **k: None), (lambda *a, **k: None)
        try:
            env = good_env(HV_SUITE="D1")
            code = hv.main(env)
        finally:
            hv.run_suite, hv.connect, hv.assert_tls = orig
        d = env["HV_OUT"]
        ev = json.load(open(os.path.join(d, [f for f in os.listdir(d) if f.endswith(".json")][0])))
        return code, ev

    def test_d1_clean_run_exits_0(self):
        code, ev = self._main_with_real_d1()
        self.assertEqual(ev["verdict"], "PASS")
        self.assertEqual(code, 0)
        self.assertEqual(len(ev["results"]["D1"]["cases"]), 15, "observations are in the written evidence")
        self.assertEqual(len(ev["requests"]), 15)

    def test_d1_platform_rejection_exits_2(self):
        code, ev = self._main_with_real_d1(probe_reject_over=65536)
        self.assertTrue(ev["verdict"].startswith("INCONCLUSIVE: chunk sizes not observed for "), ev["verdict"])
        self.assertEqual(code, 2)
        self.assertEqual(len([c for c in ev["results"]["D1"]["cases"] if "chunks" in c]), 12)

    def test_non_pass_verdicts_exit_2(self):
        for verdict, code in (("PASS", 0), ("INCONCLUSIVE: chunk sizes not observed for D1-1048576-chunked", 2),
                              ("INCONCLUSIVE: decode refused for B2-7-fffe", 2), ("FAIL", 2)):
            orig = hv.run_suite
            hv.run_suite = lambda ctx, v=verdict: v
            orig_connect, orig_assert = hv.connect, hv.assert_tls
            hv.connect, hv.assert_tls = (lambda *a, **k: None), (lambda *a, **k: None)
            try:
                self.assertEqual(hv.main(good_env(HV_SUITE="D1")), code, verdict)
            finally:
                hv.run_suite, hv.connect, hv.assert_tls = orig, orig_connect, orig_assert


@unittest.skipUnless(PG and PG_ADMIN, "local PostgreSQL stand-in not configured (HV_TEST_PG_URL, HV_TEST_PG_ADMIN_URL)")
class Integration(unittest.TestCase):
    """Each suite end to end against the local PostgreSQL 17 stand-in and the HTTP stand-ins."""

    @classmethod
    def setUpClass(cls):
        import psycopg
        cls.psycopg = psycopg
        with psycopg.connect(PG_ADMIN, autocommit=True) as c:
            c.execute("DELETE FROM public.analytics_rate")   # local stand-in only: start each test session with fresh allowances

    def mk(self, suite, **standin_kw):
        import psycopg
        kw = {"origin": ORIGIN, **standin_kw}
        st = standin.StandIn(ingest_connect=lambda: psycopg.connect(PG_ADMIN, autocommit=True, application_name="standin-ingest"), **kw)
        self.addCleanup(st.close)
        run_id = next_run_id()
        ev = hv.Evidence({"suite": suite, "run_id": run_id})
        conn = psycopg.connect(PG, autocommit=True, application_name="hv-test-main")
        self.addCleanup(conn.close)
        ctx = hv.Ctx(suite, run_id, ORIGIN, hv.Target("http", "127.0.0.1", st.port), ev, hv.DB(conn, ev, "main"), PG, None,
                     lambda url, app: psycopg.connect(url, autocommit=True, application_name=app))
        return ctx, st, ev

    def admin(self, sql, params=None):
        with self.psycopg.connect(PG_ADMIN, autocommit=True) as c:
            c.execute(sql, params)

    def write_evidence(self, ev):
        d = tempfile.mkdtemp()
        p1, p2 = ev.write(d)
        json.load(open(p1))
        return p1

    def test_readonly_snapshots_refuse_writes(self):
        ctx, _, _ = self.mk("P1-P2")
        with self.assertRaises(self.psycopg.errors.ReadOnlySqlTransaction):
            ctx.db.ro("SELECT public.analytics_rollup_pending()")

    def test_assert_tls_refuses_plaintext(self):
        ctx, _, _ = self.mk("P1-P2")
        with self.assertRaisesRegex(hv.Refused, "not using TLS"):
            hv.assert_tls(ctx.db.conn, "/x")

    def test_p1p2(self):
        ctx, st, ev = self.mk("P1-P2")
        self.assertEqual(hv.run_suite(ctx), "PASS")
        r = ev.doc["results"]
        self.assertEqual(r["P1"]["sequence"], [{"cache_size": 1, "increment_by": 1, "cycle": False}])
        self.assertEqual(r["P2"]["default_transaction_isolation"], "read committed")
        self.assertEqual({j["jobname"]: j["schedule"] for j in r["P2"]["cron_jobs"]}, hv.CRON_JOBS)
        self.assertEqual(st.requests, [], "P1-P2 sends no HTTP request")
        self.write_evidence(ev)

    def test_p2_override_is_a_finding(self):
        self.admin("ALTER ROLE service_role SET default_transaction_isolation = 'serializable'")
        try:
            ctx, _, ev = self.mk("P1-P2")
            self.assertEqual(hv.run_suite(ctx), "FAIL")
            self.assertTrue(ev.doc["results"]["P2"]["isolation_overrides"])
        finally:
            self.admin("ALTER ROLE service_role RESET default_transaction_isolation")

    def test_identity_refuses_wrong_state(self):
        self.admin("DELETE FROM supabase_migrations.schema_migrations WHERE version = '0501'")
        try:
            ctx, st, _ = self.mk("D4")
            with self.assertRaisesRegex(hv.Refused, "migration history"):
                hv.run_suite(ctx)
            self.assertEqual(st.requests, [], "no request when the database is not the expected project/state")
        finally:
            self.admin("INSERT INTO supabase_migrations.schema_migrations (version) VALUES ('0501')")

    def test_d1(self):
        ctx, st, ev = self.mk("D1")
        self.assertEqual(hv.run_suite(ctx), "PASS")
        cases = ev.doc["results"]["D1"]["cases"]
        self.assertEqual(len(cases), 15)
        for c in cases:
            self.assertEqual(c["status"], 200, c["case"])
            self.assertTrue(c["total_equals_sent"], c["case"])
            self.assertFalse(c["platform_added_or_changed_length"], c["case"])
        self.assertEqual([m for m, _ in st.requests], ["POST"] * 15)
        self.write_evidence(ev)

    def test_d1_d3_absent_probe(self):
        for s in ("D1", "D3"):
            ctx, st, ev = self.mk(s, probe=False)
            with self.assertRaisesRegex(hv.Refused, "not deployed"):
                hv.run_suite(ctx)
            self.assertEqual(len(st.requests), 1, "stops after the first request answers 404")

    def test_d3(self):
        ctx, st, ev = self.mk("D3")
        self.assertEqual(hv.run_suite(ctx), "PASS")
        cases = ev.doc["results"]["D3"]["cases"]
        self.assertEqual(len(cases), 8)
        self.assertTrue(all(c["equal_byte_for_byte"] for c in cases))
        self.assertTrue([c for c in cases if c["case"] == "B2-11-split"][0]["split_chars_decoded_once"])
        self.assertFalse(any(c["starts_with_bom"] for c in cases))
        p = self.write_evidence(ev)
        self.assertNotIn("XX", open(p).read().replace("XXXX", ""), "no request body in evidence")

    def test_d4(self):
        ctx, st, ev = self.mk("D4")
        v = hv.run_suite(ctx)
        self.assertEqual(v, "NOT FULLY PASSED: all four as expected; B9000 function-log evidence unavailable")
        rs = {w["request"]: w for w in ev.doc["results"]["D4"]["requests"]}
        self.assertEqual([w["result"] for w in rs.values()], ["as expected"] * 4)
        self.assertEqual(rs["B8192"]["stats_delta_test"], {"accepted": 1})
        self.assertEqual(rs["B8193"]["stats_delta_test"], {"rejected:bad_batch": 1})
        self.assertEqual(rs["BLIE"]["stats_delta_test"], {"rejected:bad_batch": 1})
        self.assertEqual(rs["B9000"]["stats_delta_test"], {})
        self.assertEqual(rs["B8192"]["http"]["content_length_sent"], None)
        self.assertEqual(rs["BLIE"]["http"]["content_length_sent"], 100)
        self.assertEqual(rs["BLIE"]["http"]["body_bytes"], 20480)
        self.assertEqual(ev.doc["results"]["D4"]["net_change"], {"events": 1, "bad_batch": 2})
        self.assertIn("analytics-ingest: too large", st.logs)
        self.assertEqual(st.requests[0][0], "OPTIONS")
        self.write_evidence(ev)

    def test_d4_absent_receiver_or_wrong_origin(self):
        for kw in ({"receiver": False}, {"origin": "https://other.example"}):
            ctx, st, ev = self.mk("D4", **kw)
            with self.assertRaisesRegex(hv.Refused, "absent, or does not allow"):
                hv.run_suite(ctx)
            self.assertEqual([m for m, _ in st.requests], ["OPTIONS"], "no POST when the receiver is absent")

    def test_d4_window_closed(self):
        ctx, st, ev = self.mk("D4", enabled=False)
        self.assertEqual(hv.run_suite(ctx), "INCONCLUSIVE")
        self.assertEqual([m for m, _ in st.requests], ["OPTIONS", "POST"], "stops after B8192 shows nothing")
        self.assertTrue(any("switch may be off" in x for x in ev.doc["inconclusive"]))

    def test_d4_no_headroom_sends_nothing(self):
        import psycopg
        with psycopg.connect(PG, autocommit=True) as c:
            c.execute(f"INSERT INTO public.analytics_rate_salt (day) VALUES ({hv.TODAY_SQL}) ON CONFLICT DO NOTHING")
            salt = c.execute(f"SELECT salt::text FROM public.analytics_rate_salt WHERE day = {hv.TODAY_SQL}").fetchone()[0]
        key = f"(sha256(convert_to('{salt}|unknown', 'UTF8')))"
        win = "date_bin('10 minutes', now(), timestamptz '2000-01-01')"
        self.admin(f"INSERT INTO public.analytics_rate (kind, key, win_start, n) VALUES ('net_10min', {key}, {win}, 300) "
                   f"ON CONFLICT (kind, key, win_start) DO UPDATE SET n = 300")
        try:
            ctx, st, ev = self.mk("D4")
            self.assertEqual(hv.run_suite(ctx), "INCONCLUSIVE")
            w = ev.doc["results"]["D4"]["requests"][0]
            self.assertIn("unknown_10min", w["outcome"])
            self.assertEqual([m for m, _ in st.requests], ["OPTIONS"], "no POST when a limit could refuse it")
        finally:
            self.admin(f"DELETE FROM public.analytics_rate WHERE kind = 'net_10min' AND key = {key} AND win_start = {win}")

    def test_d2(self):
        ctx, st, ev = self.mk("D2")
        v = hv.run_suite(ctx)
        self.assertEqual(v, "NOT FULLY VERIFIED: function-log evidence unavailable; "
                            "O: 1. Rejected, nothing inserted; C: accepted, exactly one row; cancellation: not verifiable on the hosted platform")
        self.assertEqual(hv.exit_code(v), 3, "expected outcomes without the log evidence: incomplete, never a pass")
        o = ev.doc["results"]["D2"]["O"]
        self.assertEqual(o["bytes"]["intended_total"], 10485760)
        self.assertIsNotNone(o["bytes"]["written_when_response_arrived"])
        self.assertLess(o["bytes"]["final_written"], 10485760, "the stand-in abandoned the upload")
        self.assertIn(o["bytes"]["sender_end_state"], ("closed_by_peer", "reset", "stopped_after_fixed_period"))
        self.assertNotEqual(o["event_ids"], ev.doc["results"]["D2"]["C"]["event_ids"])
        self.assertNotRegex(o["event_ids"][0], hv.Ids("D2", ctx.run_id).run_suffix() + "$", "O is random, not the fixed format")
        self.write_evidence(ev)

    def test_p3_without_query_visibility_is_inconclusive(self):
        self.admin("REVOKE pg_read_all_stats FROM postgres")
        ctx, st, ev = self.mk("P3")
        v = hv.run_suite(ctx)
        r = ev.doc["results"]["P3"]
        self.assertEqual(v, "INCONCLUSIVE: the waiting session could not be identified as analytics_ingest")
        self.assertFalse(r["waiter"]["identified_as_analytics_ingest"])
        self.assertEqual(r["hold_outcome"], "no identified waiter seen in time", "the 1.5 s never starts on an unidentified waiter")
        self.assertTrue(any("not inferred from http timing" in x.lower() for x in ev.doc["limitations"]))
        self.assertTrue(r["l1_id_above_watermark"] and r["next_run_reopened_today"] and r["consistency"]["ok"])

    def test_p3_with_query_visibility(self):
        self.admin("GRANT pg_read_all_stats TO postgres")
        try:
            ctx, st, ev = self.mk("P3")
            v = hv.run_suite(ctx)
            r = ev.doc["results"]["P3"]
            w = r["waiter"]
            print("\n    P3 timing:", json.dumps({**w, "session_a_lock_hold_s": r["session_a_lock_hold_s"]}), "verdict", v, file=sys.stderr)
            self.assertEqual(v, "PASS", json.dumps(r.get("checks")))
            self.assertTrue(all(r["checks"].values()))
            self.assertEqual(r["hold_outcome"], "held")
            self.assertTrue(w["identified_as_analytics_ingest"], "the waiting session is the ingest (pg_stat_activity)")
            self.assertTrue(w["observed_waiting_continuously"])
            snap = r["pg_locks_snapshot_during_hold"]
            self.assertIn({"session": "A", "granted": True}, [{k: x[k] for k in ("session", "granted")} for x in snap])
            self.assertTrue(any(x["session"] == "waiter" and x["granted"] is False and x["query_is_ingest"] for x in snap))
            # the identified ingest is confirmed waiting BEFORE the 1.5 s is counted, and A holds at least 1.5 s after that
            tl = r["timeline_ms"]
            self.assertLess(tl["rollup_returned"], tl["first_waiter_seen"])
            self.assertLess(tl["first_waiter_seen"], tl["hold_demonstrated"])
            self.assertLessEqual(tl["hold_demonstrated"], tl["commit"])
            self.assertGreaterEqual(w["hold_demonstrated_s_after_first_wait"], hv.HOLD_S)
            # Revision 11: continuous wait >= 1.5 s and < 3 s, from pg_locks sample times only; A's total hold < 3 s
            self.assertGreaterEqual(w["observed_wait_s_lower_bound"], hv.HOLD_S)
            self.assertLess(w["observed_wait_s_upper_bound"], hv.LOCK_TIMEOUT_S)
            self.assertLessEqual(w["max_sample_gap_s"], hv.P3_MAX_SAMPLE_GAP_S)
            self.assertLess(r["session_a_lock_hold_s"]["upper_bound"], hv.LOCK_TIMEOUT_S)
            self.assertTrue(r["l1_id_above_watermark"])
            self.assertTrue(r["next_run_reopened_today"])
            self.assertTrue(r["consistency"]["ok"])
            self.assertEqual(r["http"]["status"], 204)
            self.assertEqual(r["stats_delta_test"], {"accepted": 1}, "accepted, not busy")
            self.write_evidence(ev)
        finally:
            self.admin("REVOKE pg_read_all_stats FROM postgres")

    def test_p3_request_after_release_is_inconclusive(self):
        ctx, st, ev = self.mk("P3", latency_s=2.0)     # reaches the database after A's waiting window has closed
        v = hv.run_suite(ctx)
        r = ev.doc["results"]["P3"]
        self.assertTrue(v.startswith("INCONCLUSIVE: "), v)
        self.assertEqual(r["hold_outcome"], "no identified waiter seen in time")
        self.assertTrue(r["a_total_hold_under_3s"])
        self.assertTrue(any("new run-unique L1" in x for x in ev.doc["inconclusive"]))

    def test_p3_competing_waiter_is_inconclusive(self):
        import psycopg
        self.admin("GRANT pg_read_all_stats TO postgres")
        stop = threading.Event()

        def competitor():
            with psycopg.connect(PG_ADMIN, autocommit=True, application_name="competing-waiter") as c:
                while not stop.is_set():          # wait until A holds the analytics lock, then queue for it too
                    if c.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND objid = %s",
                                 (hv.lock_parts(hv.ANALYTICS_LOCK_KEY)[1],)).fetchone()[0]:
                        break
                    time.sleep(0.005)
                c.execute("BEGIN")
                c.execute("SET LOCAL lock_timeout = '5s'")
                c.execute("SELECT pg_advisory_xact_lock(%s)", (hv.ANALYTICS_LOCK_KEY,))
                c.execute("COMMIT")
        th = threading.Thread(target=competitor, daemon=True)
        th.start()
        try:
            ctx, st, ev = self.mk("P3")
            v = hv.run_suite(ctx)
            self.assertEqual(v, "INCONCLUSIVE: more than one session waited on the analytics lock (another traffic source)")
            self.assertGreaterEqual(ev.doc["results"]["P3"]["waiters"], 2)
        finally:
            stop.set()
            th.join(10)
            self.admin("REVOKE pg_read_all_stats FROM postgres")

    # ---- R2 (revision 11 R2 / A14): also run by RealReceiver against the unmodified receiver handler
    def mk_r2(self, enabled, *answers):
        """An R2 context whose function-settings reads return `answers` in order (fake_fetch functions)."""
        ctx, st, ev = self.mk("R2", enabled=enabled)
        seq = iter(answers)
        ctx.switch_reader = lambda: hv.read_switch_config(REF, TOKEN, ORIGIN, ev, next(seq))
        return ctx, st, ev

    def assert_r2_evidence_clean(self, ev):
        p = self.write_evidence(ev)
        with open(p) as f:
            text = f.read()
        self.assertNotIn(TOKEN, text)
        for v in ev.never_write:
            self.assertNotIn(v, text)
        return json.loads(text)

    def test_r2_switch_off_passes(self):
        ctx, st, ev = self.mk_r2(False, fake_fetch(), fake_fetch())
        self.assertEqual(hv.run_suite(ctx), "PASS")
        self.assertEqual([(r["method"], r["path"]) for r in ev.doc["requests"]], [("POST", "/functions/v1/analytics-ingest")],
                         "exactly one request: the batch (no OPTIONS preflight)")
        r = ev.doc["results"]["R2"]
        w = r["request"]
        self.assertEqual(w["http"]["status"], 204)
        self.assertEqual(w["result"], "as expected")
        self.assertEqual(w["stats_delta_all"], {})
        self.assertEqual(w["new_rows_in_window"], 0)
        self.assertEqual(w["after"]["rows"], {})
        self.assertEqual(w["table_totals"]["before"], w["table_totals"]["after"])
        self.assertRegex(r["synthetic_event_id"], UUID_RE)
        self.assertTrue(r["synthetic_event_id"].startswith("0a000000-00a2-"))
        self.assertTrue(r["switch_check_before"]["switch_off"] and r["switch_check_after"]["switch_off"])
        self.assertTrue(any("analytics-ingest: disabled" in x for x in ev.doc["limitations"]), "log evidence noted as separate")
        if isinstance(st, standin.StandIn):
            self.assertEqual([m for m, _ in st.requests], ["POST"])
            self.assertEqual(st.logs, ["analytics-ingest: disabled"])
        doc = self.assert_r2_evidence_clean(ev)
        self.assertEqual(doc["verdict"], "PASS")

    def test_r2_refused_before_sending(self):
        cases = [(fake_fetch(items=secrets_items(extra=[("ANALYTICS_INGEST_ENABLED", digest("true"))])), "ANALYTICS_INGEST_ENABLED is set"),
                 (fake_fetch(items=secrets_items(ANALYTICS_ENV="live")), "ANALYTICS_ENV is not exactly 'test'"),
                 (fake_fetch(items=secrets_items(drop=("ANALYTICS_ENV",))), "ANALYTICS_ENV is not set"),
                 (fake_fetch(status=403), "Edge Function Secrets: Read"),
                 (fake_fetch(exc=ConnectionResetError()), "could not be reached")]
        for fetch, msg in cases:
            with self.subTest(msg):
                ctx, st, ev = self.mk_r2(False, fetch)
                with self.assertRaisesRegex(hv.Refused, msg):
                    hv.run_suite(ctx)
                self.assertEqual(ev.doc["requests"], [], "nothing sent to the receiver")
                if isinstance(st, standin.StandIn):
                    self.assertEqual(st.requests, [])
        ctx, st, ev = self.mk("R2", enabled=False)
        with self.assertRaisesRegex(hv.Refused, "none is configured"):
            hv.run_suite(ctx)
        self.assertEqual(ev.doc["requests"], [])

    def test_r2_receiver_accepting_is_fail(self):
        """The settings say OFF but the receiver ingests anyway (e.g. settings not yet applied): FAIL, never PASS."""
        ctx, st, ev = self.mk_r2(True, fake_fetch(), fake_fetch())
        v = hv.run_suite(ctx)
        self.assertTrue(v.startswith("FAIL: the synthetic batch was stored"), v)
        w = ev.doc["results"]["R2"]["request"]
        self.assertEqual(w["stats_delta_test"], {"accepted": 1})
        self.assertNotEqual(w["table_totals"]["before"], w["table_totals"]["after"])
        self.assert_r2_evidence_clean(ev)

    def test_r2_switch_found_afterwards_is_fail(self):
        ctx, st, ev = self.mk_r2(False, fake_fetch(), fake_fetch(items=secrets_items(extra=[("ANALYTICS_INGEST_ENABLED", digest("true"))])))
        self.assertEqual(hv.run_suite(ctx), "FAIL: ANALYTICS_INGEST_ENABLED was set when the settings were re-read after the request")

    def test_r2_recheck_unavailable_or_changed_is_inconclusive(self):
        for second, msg in ((fake_fetch(exc=OSError()), "could not be reached"), (fake_fetch(status=500), "HTTP 500"),
                            (fake_fetch(items=secrets_items(ANALYTICS_ENV="live")), "ANALYTICS_ENV is not exactly 'test'")):
            with self.subTest(msg):
                ctx, st, ev = self.mk_r2(False, fake_fetch(), second)
                v = hv.run_suite(ctx)
                self.assertTrue(v.startswith("INCONCLUSIVE: the switch-off configuration could not be confirmed after the request"), v)
                self.assertIn(msg, v)
                self.assertEqual(len(ev.doc["requests"]), 1)

    def _p4(self, simulate_cron):
        import psycopg
        self.admin("DELETE FROM public.analytics_rate")      # local stand-in only: fresh allowances for each P4 run
        ctx, st, ev = self.mk("P4")
        stop = threading.Event()

        def cron():
            time.sleep(4)
            if stop.is_set() or not simulate_cron:
                return
            with psycopg.connect(PG_ADMIN, autocommit=True) as c:
                t0 = c.execute("SELECT now()").fetchone()[0]
                c.execute("SELECT public.analytics_rollup_pending()")
                c.execute("""INSERT INTO cron.job_run_details (jobid, status, start_time, end_time, command)
                             SELECT jobid, 'succeeded', %s, now(), command FROM cron.job WHERE jobname = 'analytics-rollup-recent'""", (t0,))
        th = threading.Thread(target=cron, daemon=True)
        th.start()
        idn = hv.db_identity(ctx.db)
        hv.check_identity(idn, "test")
        v = hv.suite_p4(ctx, duration_s=40)      # 63 requests in 40 s: about 95 a minute, under the suite's 100/min guard
        stop.set()
        th.join()
        return v, ev

    def test_p4(self):
        v, ev = self._p4(True)
        r = ev.doc["results"]["P4"]
        self.assertEqual(v, "PASS", json.dumps(r["checks"]))
        self.assertEqual(r["done"]["events_sent"], 250)
        self.assertEqual(r["stats_delta_test"].get("accepted"), r["done"]["unique"])
        self.assertEqual(r["stats_delta_test"].get("duplicate"), r["done"]["repeats"])
        self.write_evidence(ev)

    def test_p4_without_a_cron_run_fails(self):
        v, ev = self._p4(False)
        self.assertEqual(v, "FAIL")
        self.assertFalse(ev.doc["results"]["P4"]["checks"]["cron_succeeded_in_window"])


REAL_JS = os.environ.get("HV_TEST_REAL_RECEIVER_JS")


@unittest.skipUnless(PG and PG_ADMIN and REAL_JS and os.environ.get("NODE_PATH"),
                     "real receiver cross-check not configured (HV_TEST_REAL_RECEIVER_JS, NODE_PATH with the npm package pg)")
class RealReceiver(Integration):
    """D4, D2 and P3 against the UNMODIFIED receiver handler (gearhead-labs _shared/analytics-ingest.js, 5687519b...)."""

    def mk(self, suite, enabled=True, **_):
        import psycopg
        p = subprocess.Popen(["node", os.path.join(HERE, "real_receiver.mjs"), REAL_JS, PG_ADMIN, ORIGIN], stdout=subprocess.PIPE,
                             text=True, env={**os.environ, "RR_ENABLED": "true" if enabled else "false"})
        self.addCleanup(p.kill)
        self.rr_proc = p
        line = p.stdout.readline().strip()
        self.assertTrue(line.startswith("PORT "), line)
        run_id = next_run_id()
        ev = hv.Evidence({"suite": suite, "run_id": run_id})
        conn = psycopg.connect(PG, autocommit=True, application_name="hv-test-main")
        self.addCleanup(conn.close)
        ctx = hv.Ctx(suite, run_id, ORIGIN, hv.Target("http", "127.0.0.1", int(line.split()[1])), ev, hv.DB(conn, ev, "main"), PG,
                     None, lambda url, app: psycopg.connect(url, autocommit=True, application_name=app))
        return ctx, _Requests(), ev

    def test_d4(self):
        ctx, _, ev = self.mk("D4")
        v = hv.run_suite(ctx)
        rs = {w["request"]: w for w in ev.doc["results"]["D4"]["requests"]}
        for r in ("B8192", "B8193", "BLIE", "B9000"):
            self.assertEqual(rs[r]["result"], "as expected", r)
            self.assertEqual(rs[r]["http"]["status"], 204, r)
        self.assertEqual(rs["BLIE"]["http"]["content_length_sent"], 100)
        self.assertEqual(rs["BLIE"]["body_bytes"], 20480)
        self.assertEqual(rs["BLIE"]["stats_delta_test"], {"rejected:bad_batch": 1})
        self.assertEqual(sum(len(x) for x in rs["BLIE"]["after"]["rows"].values()), 0, "no BLIE row")
        self.assertEqual(rs["B8192"]["stats_delta_test"], {"accepted": 1})
        self.assertEqual(rs["B8193"]["stats_delta_test"], {"rejected:bad_batch": 1})
        self.assertEqual(rs["B9000"]["stats_delta_test"], {})
        self.assertEqual(ev.doc["results"]["D4"]["net_change"], {"events": 1, "bad_batch": 2})
        self.assertEqual(v, "NOT FULLY PASSED: all four as expected; B9000 function-log evidence unavailable")
        # the trailing 20,380 bytes still produced a parse error in the harness: logged, and answered only after the 204
        self.rr_proc.kill()
        log = self.rr_proc.stdout.read()
        self.assertIn("CLIENT_ERROR HPE_CLOSED_CONNECTION bytesParsed=", log)
        self.assertIn("inflight=true", log)

    def test_d4_window_closed(self):
        ctx, _, ev = self.mk("D4", enabled=False)
        self.assertEqual(hv.run_suite(ctx), "INCONCLUSIVE")

    def test_d2(self):
        ctx, _, ev = self.mk("D2")
        self.assertEqual(hv.run_suite(ctx), "NOT FULLY VERIFIED: function-log evidence unavailable; "
                                            "O: 1. Rejected, nothing inserted; C: accepted, exactly one row; "
                                            "cancellation: not verifiable on the hosted platform")
        print("\n    D2 real-receiver bytes:", json.dumps(ev.doc["results"]["D2"]["O"]["bytes"]), file=sys.stderr)

    def test_p3_with_query_visibility(self):
        Integration.test_p3_with_query_visibility(self)

    # suites that do not involve the receiver, or need stand-in features, are covered by Integration
    test_p1p2 = test_p2_override_is_a_finding = test_identity_refuses_wrong_state = None
    test_d1 = test_d1_d3_absent_probe = test_d3 = test_d4_absent_receiver_or_wrong_origin = test_d4_no_headroom_sends_nothing = None
    test_p3_without_query_visibility_is_inconclusive = test_p3_request_after_release_is_inconclusive = None
    test_p4 = test_p4_without_a_cron_run_fails = test_readonly_snapshots_refuse_writes = test_assert_tls_refuses_plaintext = None


EDGE_RUNTIME = os.environ.get("HV_TEST_EDGE_RUNTIME")   # path to a Supabase edge-runtime binary (optional)


class RealProbe(unittest.TestCase):
    """A9: hv.py's own D1 and D3 suites against the REAL b1-chunk-probe (supabase/functions/b1-chunk-probe), bound to the
    run's exact ID, under Node. RealProbeEdge runs the same against the probe inside Supabase's edge-runtime. No database:
    D1 and D3 never touch it, so the identity checks are skipped by passing no connection."""

    def serve(self, run_id):
        p = subprocess.Popen(["node", os.path.join(HERE, "real_probe.mjs"), run_id], stdout=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        return p

    def mk(self, suite, bind="this run"):
        run_id = next_run_id()
        bound = {"this run": f"hv-{run_id}", "other run": f"hv-{int(run_id) + 1}", "locked": "locked"}[bind]
        p = self.serve(bound)
        line = p.stdout.readline().strip()
        self.assertTrue(line.startswith("PORT "), line)
        ev = hv.Evidence({"suite": suite, "run_id": run_id})
        return hv.Ctx(suite, run_id, ORIGIN, hv.Target("http", "127.0.0.1", int(line.split()[1])), ev), ev

    def test_d1_passes_against_the_real_probe(self):
        ctx, ev = self.mk("D1")
        self.assertEqual(hv.run_suite(ctx), "PASS")
        cases = ev.doc["results"]["D1"]["cases"]
        self.assertEqual(len(cases), 15)
        for c in cases:
            self.assertEqual(c["status"], 200, c["case"])
            self.assertTrue(c["total_equals_sent"], c["case"])
            self.assertFalse(c["platform_added_or_changed_length"], c["case"])
        self.assertEqual(max(c["body_bytes"] for c in cases), 1048576, "the 1 MiB case ran in full")

    def test_d3_passes_against_the_real_probe(self):
        ctx, ev = self.mk("D3")
        self.assertEqual(hv.run_suite(ctx), "PASS")
        cases = ev.doc["results"]["D3"]["cases"]
        self.assertEqual(len(cases), 8, "6 cases from d3-expected.json + 2 built by the runner")
        self.assertTrue(all(c["equal_byte_for_byte"] for c in cases))
        self.assertTrue([c for c in cases if c["case"] == "B2-11-split"][0]["split_chars_decoded_once"])

    def test_probe_bound_to_another_run_is_not_deployed_for_this_run(self):
        for suite in ("D1", "D3"):
            ctx, ev = self.mk(suite, bind="other run")
            with self.assertRaisesRegex(hv.Refused, "not deployed"):
                hv.run_suite(ctx)
            self.assertEqual(len(ev.doc["requests"]), 1, "stops after the first 404")

    def test_locked_probe_answers_no_run(self):
        for suite in ("D1", "D3"):
            ctx, ev = self.mk(suite, bind="locked")
            with self.assertRaisesRegex(hv.Refused, "not deployed"):
                hv.run_suite(ctx)
            self.assertEqual(ev.doc["requests"][0]["status"], 404)


@unittest.skipUnless(EDGE_RUNTIME and os.path.isfile(EDGE_RUNTIME or ""),
                     "Supabase edge-runtime not configured (HV_TEST_EDGE_RUNTIME = path to the binary)")
class RealProbeEdge(RealProbe):
    """The same suites against the real probe deployed as it would ship (bound index.ts + probe.js + shared file) inside
    Supabase's edge-runtime, plus the behaviour checks (probe/checks.mjs) run inside that runtime."""

    def serve(self, run_id):
        p = subprocess.Popen(["node", os.path.join(os.path.dirname(HERE), "probe", "edge_serve.mjs"), EDGE_RUNTIME, run_id],
                             stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.terminate(), p.wait(10)))
        return p

    def test_behaviour_checks_inside_edge_runtime(self):
        import urllib.request
        p = self.serve("hv-123")
        port = int(p.stdout.readline().split()[1])
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/__checks", timeout=300) as r:
            doc = json.loads(r.read())
        self.assertIn("supabase-edge-runtime", doc["deno"])
        failed = [x for x in doc["results"] if not x["ok"]]
        self.assertEqual(failed, [])
        self.assertGreaterEqual(len(doc["results"]), 16)


class FakeLogs:
    """Stands in for the Management API logs endpoint. Builds the rows the hosted platform would show for the requests
    this run actually sent (read from the evidence at call time), so the tests exercise hv's attribution and comparison.
    Knobs change one fact at a time to show each rule refuses or limits."""

    def __init__(self, ctx, lines=None, added_length=None, rpc=True, extra_request=False, rpc_after_last=False,
                 lag_calls=0, status=200, message_extra=None):
        self.ctx, self.calls = ctx, []
        self.lines = {"B9000": ["analytics-ingest: too large\n"]} if lines is None else lines
        self.added_length, self.rpc, self.extra, self.rpc_after_last = added_length or {}, rpc, extra_request, rpc_after_last
        self.lag_calls, self.status, self.message_extra = lag_calls, status, message_extra
        self.rids = {}

    def __call__(self, ref, token, sql, start, end):
        self.calls.append((ref, token, sql, start, end))
        if self.status != 200:
            return self.status, b'{"message":"forbidden"}'
        sent = [r for r in self.ctx.ev.doc["requests"] if r.get("path") == self.ctx.target.receiver_path()]
        if self.extra:
            sent = sent + [{"request": "someone-else", "method": "POST", "status": 204, "content_length_sent": 50}]
        edge, fn, t = [], [], 0
        for k, r in enumerate(sent):
            rid = self.rids.setdefault(r["request"], "01a22a74-405c-7fd8-bf2e-%012x" % (k + 1))
            label = r["request"].replace("D2-", "")
            if self.rpc and r["method"] == "POST" and label not in ("B9000",) and r["request"] != "someone-else":
                t += 1
                edge.append({"timestamp": f"2026-12-01T10:00:{t:02d}.000000", "source": "edge_logs", "rid": "x",
                             "method": "POST", "path": "/rest/v1/rpc/analytics_ingest", "status": "200", "content_length": "400"})
            t += 1
            cl = self.added_length.get(r["request"], r.get("content_length_sent"))
            edge.append({"timestamp": f"2026-12-01T10:00:{t:02d}.000000", "source": "function_edge_logs", "rid": rid,
                         "method": r["method"], "path": self.ctx.target.receiver_path(), "status": str(r.get("status")),
                         "content_length": "" if cl is None else str(cl)})
            fn.append({"timestamp": f"2026-12-01T10:00:{t:02d}.000000", "rid": rid, "event_type": "Boot", "event_message": "booted (time: 26ms)"})
            for m in self.lines.get(r["request"], []):
                fn.append({"timestamp": f"2026-12-01T10:00:{t:02d}.000000", "rid": rid, "event_type": "Log", "event_message": m})
        if self.rpc_after_last:
            edge.append({"timestamp": "2026-12-01T10:00:59.000000", "source": "edge_logs", "rid": "x", "method": "POST",
                         "path": "/rest/v1/rpc/analytics_ingest", "status": "200", "content_length": "400"})
        if "function_logs" in sql:
            rows = fn
        else:
            n_edge = len([c for c in self.calls if "function_logs" not in c[2]])
            fe_keep = max(0, len([e for e in edge if e["source"] == "function_edge_logs"]) - 2) if n_edge <= self.lag_calls else None
            rows = edge
            if fe_keep is not None:
                rows, seen = [], 0
                for e in edge:
                    if e["source"] == "function_edge_logs":
                        seen += 1
                        if seen > fe_keep:
                            continue
                    rows.append(e)
        return 200, json.dumps({"result": rows, "error": None}).encode()


class LogEvidenceUnit(unittest.TestCase):
    def test_exit_codes(self):
        self.assertEqual(hv.exit_code("PASS"), 0)
        self.assertEqual(hv.exit_code("VERIFIED: O: 1. Rejected, nothing inserted; C: accepted, exactly one row; x"), 0)
        self.assertEqual(hv.exit_code("NOT FULLY PASSED: all four as expected; B9000 function-log evidence unavailable"), 3)
        self.assertEqual(hv.exit_code("NOT FULLY PASSED: all four as expected and the function log matches; B9000 "
                                      "'no database call' could not be shown from the logs"), 3)
        self.assertEqual(hv.exit_code("NOT FULLY VERIFIED: function-log evidence unavailable; O: ..."), 3)
        for v in ("FAIL: x", "INCONCLUSIVE", "INCONCLUSIVE: the platform rewrote", "NOT DETERMINED", "NOT RUN",
                  "O: 3. Not determined; C: accepted, exactly one row; cancellation: not verifiable on the hosted platform",
                  "pass", "PASS ", "REFUSED: x"):
            self.assertEqual(hv.exit_code(v), 2, v)

    def test_logs_path(self):
        p = hv.mgmt_logs_path(REF, "select 1 from logs", "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z")
        self.assertTrue(p.startswith(f"/v1/projects/{REF}/analytics/endpoints/logs?sql=select+1+from+logs&"), p)
        self.assertIn("iso_timestamp_start=2026-12-01T10%3A00%3A00Z", p)
        for bad in (hv.PRODUCTION_REF, "ABC", ""):
            with self.assertRaisesRegex(hv.Refused, "PRODUCTION|invalid"):
                hv.mgmt_logs_path(bad, "select 1", "a", "b")

    def test_reader_errors_are_limits_not_refusals(self):
        for status, body, msg in [(401, b"{}", "Analytics logs: Read"), (403, b"{}", "Analytics logs: Read"),
                                  (500, b"{}", "HTTP 500"), (200, b"nope", "not JSON"),
                                  (200, b'{"result": null, "error": {"message": "bad"}}', "error"),
                                  (200, b'{"result": [1]}', "shape"), (200, b"x" * (hv.MGMT_MAX_BYTES + 1), "too large")]:
            read = hv.make_logs_reader(REF, "tok", fetch=lambda *a, s=status, b=body: (s, b))
            with self.assertRaisesRegex(hv.LogsUnavailable, msg):
                read("select 1", "a", "b")
        read = hv.make_logs_reader(REF, "tok", fetch=lambda *a: (_ for _ in ()).throw(OSError("10.0.0.1 secret")))
        with self.assertRaises(hv.LogsUnavailable) as cm:
            read("select 1", "a", "b")
        self.assertNotIn("10.0.0.1", str(cm.exception), "only the error type is reported")
        for bad in ("", "a b", "tok\n"):
            with self.assertRaisesRegex(hv.Refused, "malformed"):
                hv.make_logs_reader(REF, bad)

    def test_queries_select_fixed_columns_only(self):
        e = hv.edge_sql("/functions/v1/analytics-ingest")
        f = hv.function_sql(["01a22a74-405c-7fd8-bf2e-c91ac61b3eea"])
        for q in (e, f):
            self.assertNotRegex(q, r"(?i)select \*|cf_connecting_ip|x_real_ip|x_forwarded_for|user_agent|request\.cf|postal|city")
        with self.assertRaises(hv.LogsUnavailable):
            hv.function_sql(["01a22a74-405c-7fd8-bf2e-c91ac61b3eea') or (1=1"])
        with self.assertRaises(hv.LogsUnavailable):
            hv.function_sql([])

    def test_logs_only_for_d4_d2_and_token_never_written(self):
        self.assertEqual(hv.LOG_SUITES, {"D4", "D2"})
        src = open(hv.__file__).read()
        self.assertIn('env.get(LOGS_TOKEN_ENV, "")]', src.split("forbidden = [", 1)[1].split("\n", 1)[0],
                      "the logs token is on the evidence never-write list")
        self.assertIn("if suite in LOG_SUITES and env.get(LOGS_TOKEN_ENV", src)


@unittest.skipUnless(PG and PG_ADMIN, "needs HV_TEST_PG_URL and HV_TEST_PG_ADMIN_URL (local PostgreSQL 17)")
class LogEvidence(unittest.TestCase):
    """D4 and D2 with function-log evidence: attribution, Revision 11's D4 log column, and every way it is limited."""

    def setUp(self):
        self._saved = (hv.LOG_PAD_S, hv.LOG_POLL_S, hv.LOG_WAIT_S)
        hv.LOG_PAD_S, hv.LOG_POLL_S, hv.LOG_WAIT_S = 0.0, 0.0, 5.0
        import psycopg
        with psycopg.connect(PG_ADMIN, autocommit=True) as c:
            c.execute("DELETE FROM public.analytics_rate")

    def tearDown(self):
        hv.LOG_PAD_S, hv.LOG_POLL_S, hv.LOG_WAIT_S = self._saved

    def run_with(self, suite, token="sbp_test_logs_token_0123456789", **fake_kw):
        ctx, st, ev = Integration.mk(self, suite)
        fake = FakeLogs(ctx, **fake_kw)
        ctx.logs_reader = hv.make_logs_reader(REF, token, fetch=fake)
        v = hv.run_suite(ctx)
        d = tempfile.mkdtemp()
        p1, p2 = ev.write(d, [token])
        text = open(p1).read() + open(p2).read()
        self.assertNotIn(token, text)
        self.assertNotRegex(text, r"\b10\.20\.30\.40\b")
        return v, ev, fake

    def test_d4_pass_with_matching_log(self):
        v, ev, fake = self.run_with("D4")
        self.assertEqual(v, "PASS")
        self.assertEqual(hv.exit_code(v), 0)
        f = ev.doc["results"]["D4"]["function_log_findings"]
        self.assertEqual(f["B9000"]["log_lines"], ["analytics-ingest: too large"])
        self.assertEqual([f[x]["db_calls"] for x in ("B8192", "B8193", "BLIE", "B9000")], [1, 1, 1, 0])
        self.assertEqual(f["BLIE"]["content_length_delivered"], "100")
        self.assertIsNone(f["B8192"]["content_length_delivered"])
        self.assertTrue(all(c[0] == REF for c in fake.calls))
        self.assertFalse(any("D4 B9000" in x for x in ev.doc["limitations"]))

    def test_d4_missing_too_large_line_is_fail(self):
        v, _, _ = self.run_with("D4", lines={})
        self.assertTrue(v.startswith("FAIL: function log differs from Revision 11: B9000"), v)

    def test_d4_unexpected_line_is_fail(self):
        v, _, _ = self.run_with("D4", lines={"B9000": ["analytics-ingest: too large"], "B8193": ["analytics-ingest: unexpected TypeError"]})
        self.assertTrue(v.startswith("FAIL: function log differs from Revision 11: B8193"), v)

    def test_d4_platform_added_length_is_inconclusive(self):
        v, ev, _ = self.run_with("D4", added_length={"B8193": 8193})
        self.assertEqual(v, "INCONCLUSIVE: the platform rewrote or added Content-Length for B8193")
        self.assertEqual(hv.exit_code(v), 2)

    def test_d4_extra_traffic_not_attributed(self):
        v, ev, _ = self.run_with("D4", extra_request=True)
        self.assertEqual(v, "NOT FULLY PASSED: all four as expected; B9000 function-log evidence unavailable")
        self.assertEqual(ev.doc["results"]["D4"]["function_log"]["status"], "not attributable")
        self.assertIn("another traffic source", ev.doc["results"]["D4"]["function_log"]["reason"])

    def test_d4_token_refused_is_incomplete_not_pass(self):
        v, ev, _ = self.run_with("D4", status=403)
        self.assertEqual(hv.exit_code(v), 3)
        self.assertIn("Analytics logs: Read", ev.doc["results"]["D4"]["function_log"]["reason"])
        self.assertTrue(any("D4 B9000" in x for x in ev.doc["limitations"]))

    def test_d4_db_calls_invisible_is_incomplete(self):
        v, ev, _ = self.run_with("D4", rpc=False)
        self.assertEqual(v, "NOT FULLY PASSED: all four as expected and the function log matches; B9000 'no database call' "
                            "could not be shown from the logs")
        self.assertEqual(hv.exit_code(v), 3)

    def test_d4_db_call_after_b9000_is_fail(self):
        v, _, _ = self.run_with("D4", rpc_after_last=True)
        self.assertEqual(v, "FAIL: function log differs from Revision 11: B9000 was followed by a database call")

    def test_d4_waits_for_late_log_lines(self):
        v, _, fake = self.run_with("D4", lag_calls=2)
        self.assertEqual(v, "PASS")
        self.assertGreaterEqual(len([c for c in fake.calls if "function_logs" not in c[2]]), 3)

    def test_d4_address_in_a_log_line_is_withheld(self):
        v, ev, _ = self.run_with("D4", lines={"B9000": ["analytics-ingest: too large"], "BLIE": ["from 10.20.30.40"]})
        self.assertTrue(v.startswith("FAIL"), v)
        self.assertEqual(ev.doc["results"]["D4"]["function_log_findings"]["BLIE"]["log_lines"],
                         ["[withheld: looked like an address]"])

    def test_d2_verified_with_log(self):
        v, ev, _ = self.run_with("D2", lines={})
        self.assertEqual(v, "VERIFIED: O: 1. Rejected, nothing inserted; C: accepted, exactly one row; "
                            "cancellation: not verifiable on the hosted platform")
        self.assertEqual(hv.exit_code(v), 0)
        r = ev.doc["results"]["D2"]
        self.assertEqual(r["function_log"]["status"], "attributed")
        self.assertEqual(r["O"]["function_log"]["request"], "D2-O")
        self.assertIn("not verifiable on the hosted platform", r["cancellation"])

    def test_d2_without_log_is_not_verified(self):
        v, _, _ = self.run_with("D2", status=401)
        self.assertTrue(v.startswith("NOT FULLY VERIFIED: function-log evidence unavailable; O: 1."), v)
        self.assertEqual(hv.exit_code(v), 3)


class _Requests:
    requests, logs = [], []


if __name__ == "__main__":
    unittest.main(verbosity=2)
