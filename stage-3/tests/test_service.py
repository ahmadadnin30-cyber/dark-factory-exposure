"""Black-box tests written from the stage-1 specification. Each test starts the service as a
subprocess with its own data directory and talks HTTP to it."""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

APP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "app.py")
FEED, SCANNER, OPS = "feed-tok", "scan-tok", "ops-tok"
FLEET = {
    "teams": [{"team_id": "t1", "token": "t1-tok"}, {"team_id": "t2", "token": "t2-tok"}],
    "deployments": [
        {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
        {"deployment_id": "d2", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]},
        {"deployment_id": "d3", "team_id": "t2", "criticality": 5, "windows": [2]},
    ],
    "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS,
}
A1 = {"advisory_id": "A1", "package": "libz",
      "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
      "severity": 75, "likelihood": 100, "day": 0}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Service:
    app = APP

    def __init__(self):
        self.data = tempfile.mkdtemp()
        self.port = free_port()
        self.proc = None
        self.keys = 0
        self.start()

    def start(self):
        env = dict(os.environ, PORT=str(self.port), DATA_DIR=self.data)
        self.proc = subprocess.Popen([sys.executable, self.app], env=env,
                                     stderr=subprocess.PIPE)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                if self.call("GET", "/health")[0] == 200:
                    return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("service did not start")

    def kill(self):
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()
        self.proc.stderr.close()

    def restart(self):
        self.kill()
        self.start()

    def stop(self):
        if self.proc.poll() is None:
            self.kill()
        shutil.rmtree(self.data, ignore_errors=True)

    def call(self, method, path, body=None, token=None, key=None, raw=None, headers=None):
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                                     method=method)
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        if key is not None:
            req.add_header("Idempotency-Key", key)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                text = r.read()
                return r.status, (json.loads(text) if text else None)
        except urllib.error.HTTPError as e:
            text = e.read()
            return e.code, (json.loads(text) if text else None)

    def post(self, path, body, token, key=None):
        self.keys += 1
        return self.call("POST", path, body, token, key or f"k{self.keys}")

    def get(self, path, token):
        return self.call("GET", path, token=token)

    def reset(self, fleet=None):
        status, _ = self.call("POST", "/_test/reset", fleet or FLEET)
        assert status == 204, status


class Base(unittest.TestCase):
    def setUp(self):
        self.s = Service()
        self.s.reset()
        self.addCleanup(self.s.stop)

    def ok(self, got, status=200):
        self.assertEqual(got[0], status, got)
        return got[1]

    def err(self, got, status, code):
        self.assertEqual(got[0], status, got)
        self.assertEqual(got[1]["error"]["code"], code, got)
        self.assertEqual(set(got[1]["error"]), {"code", "message"})

    def release(self, pkg, ver, day=0, token=FEED):
        return self.s.post("/releases", {"package": pkg, "version": ver, "day": day}, token)

    def libz(self):
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            self.ok(self.release("libz", v), 201)
        self.ok(self.s.post("/advisories", A1, FEED), 201)
        self.ok(self.s.post("/deployments/d1/scans",
                            {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]},
                            SCANNER))

    def exposures(self, token=OPS, query=""):
        return self.ok(self.s.get("/exposures" + query, token))


class Contract(Base):
    def test_health_and_unknown_route(self):
        self.assertEqual(self.s.call("GET", "/health"), (200, {"status": "ok"}))
        self.err(self.s.call("GET", "/nope", token=OPS), 404, "not_found")

    def test_auth_order(self):
        self.err(self.s.call("GET", "/summary"), 401, "unauthenticated")
        self.err(self.s.call("GET", "/summary", token="bad"), 401, "unauthenticated")
        self.err(self.s.get("/summary", FEED), 403, "forbidden")
        self.err(self.s.get("/summary", "t1-tok"), 403, "forbidden")
        self.err(self.s.call("POST", "/releases", {}, token=OPS, key="k"), 403, "forbidden")
        # 403 before 404 before 422 before key
        self.err(self.s.call("POST", "/deployments/zz/scans", {}, token=FEED, key="k"),
                 403, "forbidden")
        self.err(self.s.call("POST", "/deployments/zz/scans", {}, token=SCANNER, key="k"),
                 404, "not_found")
        self.err(self.s.call("POST", "/deployments/d1/scans", {"day": 1}, token=SCANNER),
                 422, "validation_failed")

    def test_team_reads(self):
        self.ok(self.s.get("/deployments/d1", "t1-tok"))
        self.err(self.s.get("/deployments/d1", "t2-tok"), 404, "not_found")
        self.err(self.s.get("/deployments/d1", FEED), 403, "forbidden")
        self.err(self.s.get("/exposures?deployment_id=d1", "t2-tok"), 404, "not_found")
        self.err(self.s.get("/exposures?deployment_id=nope", OPS), 404, "not_found")
        dep = self.ok(self.s.get("/deployments/d1", OPS))["deployment"]
        self.assertEqual(dep, {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                               "windows": [0, 3], "packages": [], "last_scan_day": None})

    def test_reset_validation(self):
        bad = [
            {**FLEET, "extra": 1},
            {**FLEET, "teams": [{"team_id": "t1", "token": "x"}, {"team_id": "t1", "token": "y"}]},
            {**FLEET, "ops_token": "t1-tok"},
            {**FLEET, "feed_token": ""},
            {**FLEET, "deployments": [{"deployment_id": "d", "team_id": "zz", "criticality": 1,
                                       "windows": [0]}]},
            {**FLEET, "deployments": [{"deployment_id": "d", "team_id": "t1", "criticality": 6,
                                       "windows": [0]}]},
            {**FLEET, "deployments": [{"deployment_id": "d", "team_id": "t1", "criticality": 1,
                                       "windows": [0, 0]}]},
            {**FLEET, "deployments": [{"deployment_id": "d", "team_id": "t1", "criticality": 1,
                                       "windows": []}]},
            {**FLEET, "deployments": [{"deployment_id": "d", "team_id": "t1", "criticality": True,
                                       "windows": [0]}]},
            {**FLEET, "deployments": [{"deployment_id": "d", "team_id": "t1", "criticality": 1,
                                       "windows": [7]}]},
            {k: v for k, v in FLEET.items() if k != "ops_token"},
        ]
        self.libz()
        for body in bad:
            self.err(self.s.call("POST", "/_test/reset", body), 422, "validation_failed")
        self.err(self.s.call("POST", "/_test/reset", raw=b"{nope"), 422, "validation_failed")
        self.assertEqual(len(self.exposures()["exposures"]), 1)   # nothing changed

    def test_reset_clears_everything(self):
        self.libz()
        self.ok(self.s.post("/plans", {"day": 0, "slots": 1}, OPS), 201)
        self.s.reset()
        self.assertEqual(self.ok(self.s.get("/summary", OPS)),
                         {"day": 0, "open_exposures": 0, "overdue": 0, "exploited_open": 0,
                          "risk": 0})
        self.ok(self.s.post("/plans", {"day": 0, "slots": 1}, OPS), 201)
        self.ok(self.release("libz", "1.0.0"), 201)

    def test_versions(self):
        for v in ("1.2", "01.2.3", "1.2.3.4", "1.2.3 ", "1.2.3\n", "a.b.c", "1.2.-3",
                  "1234567890.0.0", "", None, 1, "1.2.3-rc1", "+1.2.3"):
            self.err(self.release("libz", v), 422, "validation_failed")
        for v in ("0.0.0", "999999999.999999999.999999999", "1.10.0"):
            self.ok(self.release("libz", v), 201)
        self.err(self.release("libz", "1.10.0"), 409, "already_released")

    def test_names(self):
        for p in ("", "Lib", "-lib", "a" * 65, "li b", "lib_z"):
            self.err(self.release(p, "1.0.0"), 422, "validation_failed")
        self.ok(self.release("a" * 64, "1.0.0"), 201)
        self.ok(self.release("0-a", "1.0.0"), 201)
        bad = dict(A1, advisory_id="a/b")
        self.err(self.s.post("/advisories", bad, FEED), 422, "validation_failed")
        self.err(self.s.post("/advisories", dict(A1, advisory_id="x" * 65), FEED), 422,
                 "validation_failed")

    def test_day_validation_and_stale(self):
        for d in (-1, 1.5, "3", None, True, [1]):
            self.err(self.release("libz", "1.0.0", d), 422, "validation_failed")
        self.err(self.s.post("/releases", {"package": "libz", "version": "1.0.0"}, FEED),
                 422, "validation_failed")
        self.ok(self.release("libz", "1.0.0", 5), 201)
        self.err(self.release("libz", "1.1.0", 4), 409, "stale_time")
        self.ok(self.release("libz", "1.1.0", 5), 201)
        # a refusal does not raise the day
        self.err(self.release("libz", "1.1.0", 50), 409, "already_released")
        self.ok(self.release("libz", "1.2.0", 6), 201)
        self.err(self.s.post("/plans", {"day": 5, "slots": 1}, OPS), 409, "stale_time")

    def test_unknown_fields(self):
        self.err(self.s.post("/releases", {"package": "a", "version": "1.0.0", "day": 0,
                                           "x": 1}, FEED), 422, "validation_failed")
        self.err(self.s.post("/advisories", dict(A1, ranges=[{"introduced": None, "fixed": None,
                                                              "z": 1}]), FEED),
                 422, "validation_failed")
        self.err(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"package": "a", "version": "1.0.0", "x": 1}]}, SCANNER), 422, "validation_failed")
        self.err(self.s.call("POST", "/releases", raw=b"[1]", token=FEED, key="k"), 422,
                 "validation_failed")
        self.err(self.s.call("POST", "/releases", raw=b"", token=FEED, key="k"), 422,
                 "validation_failed")

    def test_advisory_validation(self):
        bad = [dict(A1, severity=101), dict(A1, severity=-1), dict(A1, severity=True),
               dict(A1, severity=5.5), dict(A1, likelihood=1001), dict(A1, ranges=[]),
               dict(A1, ranges=[{"introduced": None, "fixed": None}] * 11),
               dict(A1, ranges=[{"introduced": "1.2.0", "fixed": "1.2.0"}]),
               dict(A1, ranges=[{"introduced": "1.3.0", "fixed": "1.2.0"}]),
               dict(A1, ranges=[{"introduced": "x", "fixed": None}]),
               dict(A1, ranges=[{"introduced": None}]), dict(A1, ranges="x")]
        for body in bad:
            self.err(self.s.post("/advisories", body, FEED), 422, "validation_failed")
        good = dict(A1, ranges=[{"introduced": None, "fixed": None}] * 10, severity=0,
                    likelihood=1000)
        got = self.ok(self.s.post("/advisories", good, FEED), 201)
        self.assertEqual(got["advisory"]["exploited_day"], None)
        self.assertEqual(got["advisory"]["published_day"], 0)
        self.err(self.s.post("/advisories", good, FEED), 409, "already_exists")
        self.assertEqual(self.ok(self.s.get("/advisories/A1", OPS))["advisory"], got["advisory"])
        self.err(self.s.get("/advisories/zz", OPS), 404, "not_found")
        self.err(self.s.get("/advisories/A1", "t1-tok"), 403, "forbidden")

    def test_exploited(self):
        self.libz()
        self.err(self.s.post("/advisories/zz/exploited", {"day": 1}, FEED), 404, "not_found")
        got = self.ok(self.s.post("/advisories/A1/exploited", {"day": 2}, FEED))
        self.assertEqual(got["advisory"]["exploited_day"], 2)
        self.err(self.s.post("/advisories/A1/exploited", {"day": 3}, FEED), 409,
                 "already_exploited")
        self.assertEqual(self.exposures()["exposures"][0]["exploited"], True)

    def test_scans(self):
        self.ok(self.release("libz", "1.0.0"), 201)
        self.err(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"package": "libz", "version": "1.9.0"}]}, SCANNER), 409, "unknown_release")
        self.err(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"package": "libz", "version": "1.0.0"}] * 2}, SCANNER), 422, "validation_failed")
        got = self.ok(self.s.post("/deployments/d1/scans", {"day": 3, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        self.assertEqual(got["deployment"]["last_scan_day"], 3)
        self.ok(self.release("abc", "0.1.0", 3), 201)
        got = self.ok(self.s.post("/deployments/d1/scans", {"day": 4, "packages": [
            {"package": "libz", "version": "1.0.0"}, {"package": "abc", "version": "0.1.0"}]},
            SCANNER))
        self.assertEqual([p["package"] for p in got["deployment"]["packages"]], ["abc", "libz"])
        got = self.ok(self.s.post("/deployments/d1/scans", {"day": 5, "packages": []}, SCANNER))
        self.assertEqual(got["deployment"]["packages"], [])
        self.assertEqual(self.ok(self.s.get("/deployments/d1", OPS))["deployment"]
                         ["last_scan_day"], 5)

    def test_changes(self):
        self.err(self.s.post("/deployments/d1/changes", {"day": 1}, OPS), 422,
                 "validation_failed")
        self.err(self.s.post("/deployments/d1/changes", {"day": 1, "criticality": 0}, OPS), 422,
                 "validation_failed")
        self.err(self.s.post("/deployments/d1/changes", {"day": 1, "windows": [1, 1]}, OPS),
                 422, "validation_failed")
        got = self.ok(self.s.post("/deployments/d1/changes",
                                  {"day": 20, "criticality": 5, "windows": [1, 4]}, OPS))
        self.assertEqual((got["deployment"]["criticality"], got["deployment"]["windows"]),
                         (5, [1, 4]))
        got = self.ok(self.s.post("/deployments/d1/changes", {"day": 21, "windows": [2]}, OPS))
        self.assertEqual((got["deployment"]["criticality"], got["deployment"]["windows"]),
                         (5, [2]))
        self.err(self.s.post("/deployments/zz/changes", {"day": 21, "windows": [2]}, OPS), 404,
                 "not_found")


class Exposures(Base):
    def test_open_close_reopen(self):
        self.libz()
        e = self.exposures()["exposures"]
        self.assertEqual(e, [{"deployment_id": "d1", "advisory_id": "A1", "ecosystem": "plain",
                              "package": "libz", "version": "1.0.0", "via": ["libz"],
                              "opened_day": 0, "fix_by": 30,
                              "exploited": False, "overdue": False}])
        self.ok(self.s.post("/deployments/d1/scans", {"day": 4, "packages": [
            {"package": "libz", "version": "1.2.0"}]}, SCANNER))
        self.assertEqual(self.exposures()["exposures"], [])
        self.ok(self.s.post("/deployments/d1/scans", {"day": 9, "packages": [
            {"package": "libz", "version": "1.1.0"}]}, SCANNER))
        e = self.exposures()["exposures"][0]
        self.assertEqual((e["opened_day"], e["fix_by"], e["version"]), (9, 39, "1.1.0"))

    def test_move_between_in_range_versions_keeps_exposure(self):
        self.libz()
        self.ok(self.s.post("/deployments/d1/scans", {"day": 7, "packages": [
            {"package": "libz", "version": "1.1.0"}]}, SCANNER))
        e = self.exposures()["exposures"][0]
        self.assertEqual((e["opened_day"], e["fix_by"], e["version"]), (0, 30, "1.1.0"))

    def test_publication_opens_for_running_deployments(self):
        self.ok(self.release("libz", "1.0.0"), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        self.ok(self.s.post("/deployments/d2/scans", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        self.ok(self.s.post("/advisories", dict(A1, day=5, severity=95), FEED), 201)
        rows = self.exposures()["exposures"]
        self.assertEqual([(r["deployment_id"], r["opened_day"], r["fix_by"]) for r in rows],
                         [("d1", 5, 12), ("d2", 5, 12)])

    def test_bands(self):
        for sev, days in ((100, 7), (90, 7), (89, 30), (70, 30), (69, 90), (40, 90), (39, 180),
                          (0, 180)):
            self.s.reset()
            self.ok(self.release("libz", "1.0.0"), 201)
            self.ok(self.s.post("/deployments/d1/scans", {"day": 10, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCANNER))
            self.ok(self.s.post("/advisories", dict(A1, severity=sev, day=10), FEED), 201)
            self.assertEqual(self.exposures()["exposures"][0]["fix_by"], 10 + days, sev)

    def test_any_range_counts_and_open_ended(self):
        self.ok(self.release("libz", "2.5.0"), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"package": "libz", "version": "2.5.0"}]}, SCANNER))
        adv = dict(A1, ranges=[{"introduced": "1.0.0", "fixed": "1.2.0"},
                               {"introduced": "2.5.0", "fixed": None}])
        self.ok(self.s.post("/advisories", adv, FEED), 201)
        self.assertEqual(len(self.exposures()["exposures"]), 1)

    def test_overdue_and_summary(self):
        self.libz()
        self.assertEqual(self.ok(self.s.get("/summary", OPS)),
                         {"day": 0, "open_exposures": 1, "overdue": 0, "exploited_open": 0,
                          "risk": 3 * 75})
        self.ok(self.s.post("/advisories/A1/exploited", {"day": 1}, FEED))
        self.assertEqual(self.ok(self.s.get("/summary", OPS))["risk"], 3 * 75 * 10)
        self.ok(self.release("other", "1.0.0", 31), 201)
        got = self.ok(self.s.get("/summary", OPS))
        self.assertEqual((got["day"], got["overdue"], got["risk"]),
                         (31, 1, 3 * 75 * 10 * 5))
        self.assertTrue(self.exposures()["exposures"][0]["overdue"])
        self.ok(self.s.post("/deployments/d1/changes", {"day": 32, "criticality": 1}, OPS))
        self.assertEqual(self.ok(self.s.get("/summary", OPS))["risk"], 75 * 10 * 5)
        # fix_by never moves
        self.assertEqual(self.exposures()["exposures"][0]["fix_by"], 30)

    def test_paging(self):
        self.ok(self.release("libz", "1.0.0"), 201)
        for d in ("d1", "d2", "d3"):
            self.ok(self.s.post(f"/deployments/{d}/scans", {"day": 0, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        for i in (3, 1, 2, 10):
            self.ok(self.s.post("/advisories", dict(A1, advisory_id=f"A{i}"), FEED), 201)
        every = [(r["deployment_id"], r["advisory_id"]) for r in self.exposures()["exposures"]]
        self.assertEqual(len(every), 12)
        self.assertEqual(every, sorted(every))
        self.assertEqual(every[:5], [("d1", "A1"), ("d1", "A10"), ("d1", "A2"), ("d1", "A3"),
                                     ("d2", "A1")])
        seen, after = [], None
        while True:
            q = "?limit=5" + (f"&after={after}" if after else "")
            page = self.exposures(query=q)
            seen += [(r["deployment_id"], r["advisory_id"]) for r in page["exposures"]]
            if not page["has_more"]:
                break
            last = page["exposures"][-1]
            after = f"{last['deployment_id']}/{last['advisory_id']}"
        self.assertEqual(seen, every)
        page = self.exposures(query="?limit=4")
        self.assertTrue(page["has_more"])
        page = self.exposures(query="?limit=12")
        self.assertFalse(page["has_more"])
        page = self.exposures(query="?deployment_id=d2&limit=3&after=d2/A10")
        self.assertEqual([r["advisory_id"] for r in page["exposures"]], ["A2", "A3"])
        self.assertEqual(self.exposures(query="?after=d9/A1")["exposures"], [])
        self.assertEqual(len(self.exposures("t1-tok")["exposures"]), 8)
        self.assertEqual(len(self.exposures("t2-tok")["exposures"]), 4)
        for q in ("?limit=0", "?limit=501", "?limit=x", "?limit=", "?limit=-1", "?limit=1.5",
                  "?after=d1", "?after=d1/A1/x", "?after=/A1", "?after=d1/", "?after=d%201/A1"):
            self.err(self.s.get("/exposures" + q, OPS), 422, "validation_failed")
        self.err(self.s.get("/exposures?deployment_id=zz&limit=0", OPS), 404, "not_found")
        self.ok(self.s.get("/exposures?limit=500", OPS))


class Plans(Base):
    def plan(self, day, slots):
        return self.ok(self.s.post("/plans", {"day": day, "slots": slots}, OPS), 201)["plan"]

    def test_basic_and_once_a_day(self):
        self.libz()
        plan = self.plan(0, 5)
        self.assertEqual(plan, {"day": 0, "slots": 5, "upgrades": [
            {"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}]})
        self.err(self.s.post("/plans", {"day": 0, "slots": 1}, OPS), 409, "already_planned")
        self.assertEqual(self.exposures()["exposures"][0]["version"], "1.0.0")  # rule 1
        self.assertEqual(self.ok(self.s.get("/deployments/d1", OPS))["deployment"]
                         ["packages"][0]["version"], "1.0.0")
        for bad in ({"day": 1, "slots": -1}, {"day": 1, "slots": 1001}, {"day": 1},
                    {"day": 1, "slots": True}, {"day": 1, "slots": 1, "x": 1}):
            self.err(self.s.post("/plans", bad, OPS), 422, "validation_failed")
        self.assertEqual(self.plan(1, 0)["upgrades"], [])

    def test_window_and_closing_version(self):
        self.libz()                       # d1 windows 0,3; day 1 is outside
        self.assertEqual(self.plan(1, 5)["upgrades"], [])
        self.assertEqual(len(self.plan(3, 5)["upgrades"]), 1)

    def test_one_upgrade_closes_everything_on_the_package(self):
        self.libz()
        self.ok(self.s.post("/advisories", dict(A1, advisory_id="A2", severity=10,
                ranges=[{"introduced": None, "fixed": "1.1.0"}]), FEED), 201)
        up = self.plan(0, 9)["upgrades"]
        self.assertEqual(up, [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}])

    def test_does_not_step_into_a_worse_range(self):
        self.libz()
        self.ok(self.release("libz", "1.3.0"), 201)
        self.ok(self.s.post("/advisories", dict(A1, advisory_id="B", severity=99,
                ranges=[{"introduced": "1.2.0", "fixed": "1.3.0"}]), FEED), 201)
        up = self.plan(0, 9)["upgrades"]
        self.assertEqual(up, [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.3.0"}])

    def test_slots_are_filled_and_ranked(self):
        # d2 runs every day, d1 only on days 0 and 3, d3 only on day 2
        self.ok(self.release("libz", "1.0.0"), 201)
        self.ok(self.release("libz", "1.2.0"), 201)
        self.ok(self.release("libq", "1.0.0"), 201)
        self.ok(self.release("libq", "2.0.0"), 201)
        for d in ("d1", "d2"):
            self.ok(self.s.post(f"/deployments/{d}/scans", {"day": 0, "packages": [
                {"package": "libz", "version": "1.0.0"},
                {"package": "libq", "version": "1.0.0"}]}, SCANNER))
        self.ok(self.s.post("/advisories", A1, FEED), 201)
        self.ok(self.s.post("/advisories", dict(A1, advisory_id="Q", package="libq",
                severity=50, ranges=[{"introduced": None, "fixed": "2.0.0"}]), FEED), 201)
        four = self.plan(0, 10)["upgrades"]
        self.assertEqual(len(four), 4)
        self.assertEqual(len({(u["deployment_id"], u["package"]) for u in four}), 4)
        self.s.reset()
        # slots limit
        self.ok(self.release("libz", "1.0.0"), 201)
        self.ok(self.release("libz", "1.2.0"), 201)
        for d in ("d1", "d2"):
            self.ok(self.s.post(f"/deployments/{d}/scans", {"day": 0, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        self.ok(self.s.post("/advisories", A1, FEED), 201)
        one = self.plan(0, 1)["upgrades"]
        self.assertEqual(one, [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}])

    def test_rarely_windowed_deployment_goes_first(self):
        # d3 (crit 5) only has day 2; d2 (crit 1) has every day. Same advisory, one slot.
        self.ok(self.release("libz", "1.0.0"), 201)
        self.ok(self.release("libz", "1.2.0"), 201)
        for d in ("d2", "d3"):
            self.ok(self.s.post(f"/deployments/{d}/scans", {"day": 0, "packages": [
                {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        self.ok(self.s.post("/advisories", A1, FEED), 201)
        up = self.plan(2, 1)["upgrades"]
        self.assertEqual(up[0]["deployment_id"], "d3")

    def test_a_closing_upgrade_outranks_a_non_closing_one(self):
        self.libz()                       # 1.0.0 runs, A1 covers 1.0.0 to 1.2.0
        self.ok(self.s.post("/advisories", dict(A1, advisory_id="B", severity=99,
                ranges=[{"introduced": "1.2.0", "fixed": None}]), FEED), 201)
        up = self.plan(0, 3)["upgrades"]   # 1.1.0 closes nothing; 1.2.0 closes A1, opens B
        self.assertEqual(up, [{"deployment_id": "d1", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}])

    def test_no_closing_release_means_no_upgrade(self):
        self.ok(self.release("libz", "1.0.0"), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, SCANNER))
        self.ok(self.s.post("/advisories", dict(A1, ranges=[{"introduced": None,
                                                            "fixed": None}]), FEED), 201)
        self.ok(self.release("libz", "1.0.1"), 201)
        self.assertEqual(self.plan(0, 3)["upgrades"], [])


class Tokens(Base):
    def test_rotation(self):
        got = self.ok(self.s.post("/tokens", {"role": "feed", "token": "feed2", "day": 4}, OPS))
        self.assertNotIn("feed2", json.dumps(got))
        self.err(self.release("libz", "1.0.0"), 401, "unauthenticated")
        self.ok(self.release("libz", "1.0.0", 4, token="feed2"), 201)
        got = self.ok(self.s.post("/tokens", {"team_id": "t1", "token": "n1", "day": 5}, OPS))
        self.assertEqual(got, {"token": {"team_id": "t1", "day": 5}})
        self.err(self.s.get("/deployments/d1", "t1-tok"), 401, "unauthenticated")
        self.ok(self.s.get("/deployments/d1", "n1"))
        self.err(self.s.post("/tokens", {"team_id": "t2", "token": "t1-tok", "day": 6}, OPS),
                 409, "token_taken")
        self.err(self.s.post("/tokens", {"team_id": "t2", "token": "n1", "day": 6}, OPS),
                 409, "token_taken")
        self.err(self.s.post("/tokens", {"role": "scanner", "token": OPS, "day": 6}, OPS),
                 409, "token_taken")
        self.err(self.s.post("/tokens", {"team_id": "zz", "token": "q", "day": 6}, OPS), 404,
                 "not_found")
        for body in ({"token": "q", "day": 6}, {"team_id": "t1", "role": "feed", "token": "q",
                                                "day": 6},
                     {"role": "ops", "token": "q", "day": 6}, {"team_id": "t1", "day": 6},
                     {"team_id": "t1", "token": "", "day": 6},
                     {"team_id": "t1", "token": "q", "day": 6, "x": 1}):
            self.err(self.s.post("/tokens", body, OPS), 422, "validation_failed")

    def test_keys_survive_token_change(self):
        self.ok(self.s.call("POST", "/releases", {"package": "a", "version": "1.0.0", "day": 0},
                            FEED, "same"), 201)
        self.ok(self.s.post("/tokens", {"role": "feed", "token": "feed2", "day": 1}, OPS))
        again = self.s.call("POST", "/releases", {"package": "a", "version": "1.0.0", "day": 0},
                            "feed2", "same")
        self.assertEqual(again[0], 201)


class Retries(Base):
    def test_header_required(self):
        body = {"package": "a", "version": "1.0.0", "day": 0}
        self.err(self.s.call("POST", "/releases", body, FEED), 422, "validation_failed")
        self.err(self.s.call("POST", "/releases", body, FEED, ""), 422, "validation_failed")
        self.err(self.s.call("POST", "/releases", body, FEED, "k" * 201), 422,
                 "validation_failed")
        self.ok(self.s.call("POST", "/releases", body, FEED, "k" * 200), 201)

    def test_replay_and_reuse(self):
        body = {"package": "a", "version": "1.0.0", "day": 3}
        first = self.s.call("POST", "/releases", body, FEED, "r1")
        self.assertEqual(first[0], 201)
        self.assertEqual(self.s.call("POST", "/releases", dict(reversed(body.items())), FEED,
                                     "r1"), first)
        self.err(self.s.call("POST", "/releases", dict(body, version="1.0.1"), FEED, "r1"), 409,
                 "idempotency_key_reuse")
        self.err(self.s.call("POST", "/advisories", dict(A1), FEED, "r1"), 409,
                 "idempotency_key_reuse")
        # a repeat of the earlier request returns its response even when it is now stale
        self.ok(self.release("a", "2.0.0", 10), 201)
        self.assertEqual(self.s.call("POST", "/releases", body, FEED, "r1"), first)
        # a refusal is replayed too
        refused = self.s.call("POST", "/releases", dict(body, day=2), FEED, "r2")
        self.err(refused, 409, "stale_time")
        self.assertEqual(self.s.call("POST", "/releases", dict(body, day=2), FEED, "r2"), refused)
        # keys are per caller
        self.assertEqual(self.s.call("POST", "/deployments/d1/scans", {"day": 20, "packages": []},
                                     SCANNER, "r1")[0], 200)

    def test_replay_after_state_changed(self):
        self.ok(self.release("libz", "1.0.0"), 201)
        body = {"day": 1, "packages": [{"package": "libz", "version": "1.1.0"}]}
        first = self.s.call("POST", "/deployments/d1/scans", body, SCANNER, "s")
        self.err(first, 409, "unknown_release")
        self.ok(self.release("libz", "1.1.0", 1), 201)
        self.assertEqual(self.s.call("POST", "/deployments/d1/scans", body, SCANNER, "s"),
                         first)

    def test_one_effect_under_concurrency(self):
        results = []
        body = {"package": "a", "version": "1.0.0", "day": 0}

        def go():
            results.append(self.s.call("POST", "/releases", body, FEED, "same"))
        threads = [threading.Thread(target=go) for _ in range(30)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual({(s, json.dumps(b)) for s, b in results}.__len__(), 1)
        self.assertEqual(results[0][0], 201)


class Durability(Base):
    def snapshot(self):
        s = self.s
        return (s.get("/summary", OPS), s.get("/exposures", OPS),
                s.get("/deployments/d1", OPS), s.get("/advisories/A1", OPS))

    def test_state_survives_kill(self):
        self.libz()
        self.ok(self.s.post("/advisories/A1/exploited", {"day": 2}, FEED))
        self.ok(self.s.post("/deployments/d1/changes", {"day": 3, "criticality": 4}, OPS))
        self.ok(self.s.post("/tokens", {"role": "feed", "token": "feed2", "day": 3}, OPS))
        plan = self.ok(self.s.post("/plans", {"day": 3, "slots": 2}, OPS, "pk"), 201)
        before = self.snapshot()
        self.s.restart()
        self.assertEqual(self.snapshot(), before)
        self.err(self.s.post("/releases", {"package": "x", "version": "1.0.0", "day": 3}, FEED),
                 401, "unauthenticated")
        self.ok(self.s.post("/releases", {"package": "x", "version": "1.0.0", "day": 3},
                            "feed2"), 201)
        self.assertEqual(self.s.call("POST", "/plans", {"day": 3, "slots": 2}, OPS, "pk"),
                         (201, plan))
        self.err(self.s.post("/plans", {"day": 3, "slots": 2}, OPS), 409, "already_planned")
        self.err(self.s.post("/releases", {"package": "x", "version": "0.1.0", "day": 2},
                             "feed2"), 409, "stale_time")
        self.err(self.s.post("/tokens", {"team_id": "t1", "token": FEED, "day": 4}, OPS), 409,
                 "token_taken")

    def test_survives_repeated_kills_with_load(self):
        self.libz()

        def worker(n):
            for i in range(15):
                self.s.post("/releases", {"package": f"p{n}", "version": f"1.{i}.0", "day": 0},
                            FEED)
        threads = [threading.Thread(target=worker, args=(n,)) for n in range(20)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        before = self.snapshot()
        count = len(self.ok(self.s.get("/deployments/d1", OPS)))
        for _ in range(3):
            self.s.restart()
        self.assertEqual(self.snapshot(), before)
        self.assertGreater(count, 0)
        for n in range(20):
            self.err(self.release(f"p{n}", "1.14.0"), 409, "already_released")

    def test_acknowledged_writes_survive_kill_mid_traffic(self):
        acked = []
        stop = threading.Event()

        def writer(n):
            i = 0
            while not stop.is_set():
                i += 1
                try:
                    st, _ = self.s.call("POST", "/releases",
                                        {"package": f"w{n}", "version": f"1.{i}.0", "day": 0},
                                        FEED, f"w{n}-{i}")
                except OSError:
                    continue
                if st == 201:
                    acked.append((n, i))
        threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
        [t.start() for t in threads]
        time.sleep(1.0)
        self.s.proc.send_signal(signal.SIGKILL)
        self.s.proc.wait()
        stop.set()
        [t.join() for t in threads]
        self.s.start()
        self.assertGreater(len(acked), 10)
        for n, i in acked:
            self.err(self.release(f"w{n}", f"1.{i}.0"), 409, "already_released")

    def test_torn_tail_is_ignored(self):
        self.libz()
        before = self.snapshot()
        self.s.kill()
        with open(os.path.join(self.s.data, "journal.jsonl"), "ab") as f:
            f.write(b'{"op":["release",{"package":"zzz"')
        self.s.start()
        self.assertEqual(self.snapshot(), before)
        self.ok(self.release("zzz", "1.0.0"), 201)
        self.s.restart()
        self.err(self.release("zzz", "1.0.0"), 409, "already_released")

    def test_reset_is_durable(self):
        self.libz()
        self.s.reset()
        self.s.restart()
        self.assertEqual(self.exposures()["exposures"], [])
        self.ok(self.release("libz", "1.0.0"), 201)


class Transfer(Base):
    def test_export_import_roundtrip(self):
        self.libz()
        self.ok(self.s.post("/advisories/A1/exploited", {"day": 2}, FEED))
        self.ok(self.s.post("/deployments/d1/changes", {"day": 3, "windows": [4]}, OPS))
        self.ok(self.s.post("/tokens", {"team_id": "t2", "token": "n2", "day": 3}, OPS))
        plan = self.ok(self.s.post("/plans", {"day": 4, "slots": 2}, OPS, "pk"), 201)
        status, doc = self.s.call("GET", "/_test/export")
        self.assertEqual(status, 200)
        fresh = Service()
        self.addCleanup(fresh.stop)
        self.assertEqual(fresh.call("POST", "/_test/import", doc)[0], 204)
        for path in ("/summary", "/exposures", "/deployments/d1", "/advisories/A1"):
            self.assertEqual(fresh.get(path, OPS), self.s.get(path, OPS), path)
        self.assertEqual(fresh.call("POST", "/plans", {"day": 4, "slots": 2}, OPS, "pk"),
                         (201, plan))
        self.assertEqual(fresh.get("/deployments/d3", "n2")[0], 200)
        self.assertEqual(fresh.get("/deployments/d3", "t2-tok")[0], 401)
        self.assertEqual(fresh.post("/tokens", {"team_id": "t1", "token": "t2-tok", "day": 5},
                                    OPS)[0], 409)
        fresh.restart()
        self.assertEqual(fresh.get("/summary", OPS), self.s.get("/summary", OPS))
        self.assertEqual(fresh.call("POST", "/plans", {"day": 4, "slots": 2}, OPS, "pk"),
                         (201, plan))

    def test_import_rejects_foreign_documents(self):
        self.libz()
        _, doc = self.s.call("GET", "/_test/export")
        broken = json.loads(json.dumps(doc))
        broken["state"]["day"] += 1
        wrong = json.loads(json.dumps(doc))
        wrong["format"] = "other"
        for body in ({}, [], "x", None, FLEET, wrong, broken, {"format": doc["format"]},
                     {**doc, "extra": 1}):
            got = self.s.call("POST", "/_test/import", body)
            self.err(got, 422, "validation_failed")
        self.err(self.s.call("POST", "/_test/import", raw=b"{{"), 422, "validation_failed")
        self.assertEqual(len(self.exposures()["exposures"]), 1)

    def test_import_replaces_state_and_is_durable(self):
        _, empty = self.s.call("GET", "/_test/export")
        self.libz()
        self.assertEqual(self.s.call("POST", "/_test/import", empty)[0], 204)
        self.assertEqual(self.exposures()["exposures"], [])
        self.s.restart()
        self.assertEqual(self.exposures()["exposures"], [])


class Volume(Base):
    def test_full_volume_is_fast(self):
        s = self.s
        teams = [{"team_id": f"t{i}", "token": f"tk{i}"} for i in range(20)]
        deps = [{"deployment_id": f"d{i:03}", "team_id": f"t{i % 20}", "criticality": 1 + i % 5,
                 "windows": [i % 7, (i + 3) % 7]} for i in range(300)]
        s.reset({"teams": teams, "deployments": deps, "feed_token": FEED,
                 "scanner_token": SCANNER, "ops_token": OPS})
        for p in range(100):
            for v in range(30):
                s.post("/releases", {"package": f"p{p}", "version": f"1.{v}.0", "day": 0}, FEED)
        for a in range(600):
            s.post("/advisories", {"advisory_id": f"A{a}", "package": f"p{a % 100}",
                                   "ranges": [{"introduced": f"1.{a % 5}.0",
                                               "fixed": f"1.{5 + a % 20}.0"}],
                                   "severity": a % 101, "likelihood": a % 1001, "day": 0}, FEED)
        for i, d in enumerate(deps):
            s.post(f"/deployments/{d['deployment_id']}/scans", {"day": 1, "packages": [
                {"package": f"p{(i + k) % 100}", "version": f"1.{(i + k) % 10}.0"}
                for k in range(30)]}, SCANNER)
        slow = []
        for day in range(2, 20):
            t = time.time()
            self.ok(s.post("/plans", {"day": day, "slots": 1000}, OPS), 201)
            slow.append(time.time() - t)
        self.assertLess(max(slow), 0.8, slow)
        t = time.time()
        self.assertEqual(s.call("GET", "/_test/export")[0], 200)
        self.assertLess(time.time() - t, 3)
        t = time.time()
        self.assertEqual(s.get("/summary", OPS)[0], 200)
        self.assertEqual(s.get("/exposures?limit=500", OPS)[0], 200)
        self.assertLess(time.time() - t, 0.5)


if __name__ == "__main__":
    unittest.main()
