"""Stage-3 tests for reading the past (`as_of`), written from the specification."""
import copy
import json
import os
import random
import sys
import time
import unittest
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_service import (A1, APP, FEED, FLEET, OPS, SCANNER, Base, Service)  # noqa: E402
from test_stage3 import FromStageTwo, StageTwo, Stage3Base, populate, req  # noqa: E402

sys.path.insert(0, os.path.dirname(APP))
import app as service_module  # noqa: E402

TEAMS = ("t1-tok", "t2-tok")
DEPLOYMENTS = ("d1", "d2", "d3")


def snapshot(svc):
    """Everything the service answers about the fleet now, for ops and both teams."""
    out = {"summary": svc.get("/summary", OPS)}
    for token in (OPS,) + TEAMS:
        out[f"exposures/{token}"] = svc.get("/exposures?limit=500", token)
        for dep in DEPLOYMENTS:
            out[f"deployment/{dep}/{token}"] = svc.get(f"/deployments/{dep}", token)
    return out


def as_of_snapshot(svc, day):
    out = {"summary": svc.get(f"/summary?as_of={day}", OPS)}
    for token in (OPS,) + TEAMS:
        out[f"exposures/{token}"] = svc.get(f"/exposures?limit=500&as_of={day}", token)
        for dep in DEPLOYMENTS:
            out[f"deployment/{dep}/{token}"] = svc.get(f"/deployments/{dep}?as_of={day}", token)
    return out


class Timeline(Stage3Base):
    """A fleet that changes every day; the answers recorded at the end of each day must come
    back identically through `as_of`, now, after a restart and after an export and import."""

    def script(self, svc, rnd, days=24, ecosystems=("plain", "heron")):
        """Run a random timeline; returns {day: snapshot at the end of the day}."""
        recorded = {}
        released = {}
        keys = [(e, f"p{i}") for e in ecosystems for i in range(4)]
        ver = lambda e, i: f"1.{i}.0" if e == "plain" else f"1.{i}"  # noqa: E731
        adv_no = 0
        advisories = []
        for day in range(days):
            for _ in range(rnd.randint(1, 3)):
                eco, name = rnd.choice(keys)
                v = rnd.randint(0, 5)
                if v in released.setdefault((eco, name), set()):
                    continue
                requires = []
                for other in rnd.sample([k for k in keys if k[0] == eco and k[1] != name],
                                        rnd.randint(0, 2)):
                    requires.append(req(other[1]))
                released[(eco, name)].add(v)
                body = {"package": name, "version": ver(eco, v), "day": day,
                        "ecosystem": eco, "requires": requires}
                self.assertIn(svc.post("/releases", body, FEED)[0], (201,))
            if rnd.random() < 0.5:
                eco, name = rnd.choice(keys)
                hi = rnd.randint(1, 5)
                lo = rnd.choice([None, rnd.randint(0, hi - 1)])
                aid = f"A{adv_no}"
                adv_no += 1
                advisories.append(aid)
                svc.post("/advisories", {
                    "advisory_id": aid, "package": name, "ecosystem": eco, "severity":
                    rnd.randint(0, 100), "likelihood": rnd.randint(0, 1000), "day": day,
                    "ranges": [{"introduced": None if lo is None else ver(eco, lo),
                                "fixed": ver(eco, hi)}]}, FEED)
            if advisories and rnd.random() < 0.25:
                svc.post(f"/advisories/{rnd.choice(advisories)}/exploited", {"day": day}, FEED)
            if rnd.random() < 0.3:
                dep = rnd.choice(DEPLOYMENTS)
                svc.post(f"/deployments/{dep}/changes", {
                    "day": day, "criticality": rnd.randint(1, 5)}, OPS)
            for dep in DEPLOYMENTS:
                if rnd.random() < 0.6:
                    packs = []
                    for eco, name in keys:
                        have = sorted(released.get((eco, name), ()))
                        if have and rnd.random() < 0.6:
                            packs.append({"ecosystem": eco, "package": name,
                                          "version": ver(eco, rnd.choice(have))})
                    svc.post(f"/deployments/{dep}/scans", {"day": day, "packages": packs},
                             SCANNER)
            recorded[day] = snapshot(svc)
        return recorded

    def check_all(self, svc, recorded):
        for day, want in recorded.items():
            got = as_of_snapshot(svc, day)
            for name in want:
                a, b = got[name], want[name]
                self.assertEqual(a, b, f"day {day} {name}")

    def test_every_day_comes_back_through_as_of(self):
        for seed in range(3):
            self.s.reset(copy.deepcopy(FLEET))
            recorded = self.script(self.s, random.Random(seed))
            self.assertTrue(any(r["exposures/ops-tok"][1]["exposures"]
                                for r in recorded.values()))
            self.check_all(self.s, recorded)
            self.s.restart()
            self.check_all(self.s, recorded)
            _, doc = self.s.call("GET", "/_test/export")
            fresh = Service()
            self.addCleanup(fresh.stop)
            self.assertEqual(fresh.call("POST", "/_test/import", doc)[0], 204)
            self.check_all(fresh, recorded)
            fresh.restart()
            self.check_all(fresh, recorded)

    def test_the_highest_day_equals_no_as_of(self):
        self.s.reset(copy.deepcopy(FLEET))
        recorded = self.script(self.s, random.Random(11))
        top = max(recorded)
        self.assertEqual(as_of_snapshot(self.s, top), snapshot(self.s))
        for query in ("", "&ecosystem=heron", "&deployment_id=d2", "&limit=2"):
            self.assertEqual(
                self.s.get(f"/exposures?as_of={top}{query}", OPS),
                self.s.get(f"/exposures?{query[1:]}" if query else "/exposures", OPS), query)


class Semantics(Stage3Base):
    def setUp(self):
        super().setUp()
        self.ok(self.rel("libz", "1.0.0"), 201)
        self.ok(self.rel("libz", "1.1.0"), 201)
        self.ok(self.rel("libz", "1.2.0"), 201)

    def day(self, n):
        self.ok(self.rel("tick", f"1.{n}.0", day=n), 201)

    def at(self, day, path="/exposures", token=OPS, extra=""):
        sep = "&" if "?" in path else "?"
        return self.s.get(f"{path}{sep}as_of={day}{extra}", token)

    def test_open_close_reopen_and_same_day_flicker(self):
        self.adv("A1", "libz", "1.0.0", "1.2.0", day=1)           # day 1
        self.scan("d1", 2, ("libz", "1.0.0"))                       # opens on 2
        self.day(3)
        self.scan("d1", 4, ("libz", "1.2.0"))                       # closes on 4
        self.scan("d1", 5, ("libz", "1.0.0"))                       # opens on 5
        self.scan("d1", 5, ("libz", "1.2.0"))                       # and closes on 5
        self.day(6)
        self.scan("d1", 7, ("libz", "1.1.0"))                       # new exposure on 7
        self.scan("d1", 7, ("libz", "1.0.0"))                       # same day: version moves
        self.day(8)
        rows = lambda d: self.ok(self.at(d))["exposures"]  # noqa: E731
        self.assertEqual(rows(1), [])
        self.assertEqual([(r["opened_day"], r["version"]) for r in rows(2)], [(2, "1.0.0")])
        self.assertEqual(len(rows(3)), 1)
        self.assertEqual(rows(4), [])
        self.assertEqual(rows(5), [])                  # opened and closed the same day
        self.assertEqual([(r["opened_day"], r["fix_by"]) for r in rows(7)], [(7, 37)])
        self.assertEqual([(r["opened_day"], r["version"]) for r in rows(8)], [(7, "1.0.0")])
        # the version it had then
        self.scan("d1", 9, ("libz", "1.1.0"))
        self.assertEqual(rows(8)[0]["version"], "1.0.0")
        self.assertEqual(rows(9)[0]["version"], "1.1.0")

    def test_exploited_and_overdue_follow_the_day(self):
        self.adv("A1", "libz", "1.0.0", "1.2.0", sev=95)           # fix_by = opened + 7
        self.scan("d1", 0, ("libz", "1.0.0"))
        for n in range(1, 12):
            self.day(n)
            if n == 5:
                self.ok(self.s.post("/advisories/A1/exploited", {"day": 5}, FEED))
        row = lambda d: self.ok(self.at(d))["exposures"][0]  # noqa: E731
        self.assertEqual((row(4)["exploited"], row(4)["overdue"]), (False, False))
        self.assertEqual((row(5)["exploited"], row(5)["overdue"]), (True, False))
        self.assertEqual((row(7)["exploited"], row(7)["overdue"]), (True, False))   # = fix_by
        self.assertEqual((row(8)["exploited"], row(8)["overdue"]), (True, True))
        # the summary: criticality 3 x severity 95 x (10 exploited) x (5 overdue)
        self.assertEqual(self.ok(self.at(4, "/summary")),
                         {"day": 4, "open_exposures": 1, "overdue": 0, "exploited_open": 0,
                          "risk": 3 * 95})
        self.assertEqual(self.ok(self.at(6, "/summary"))["risk"], 3 * 95 * 10)
        self.assertEqual(self.ok(self.at(9, "/summary")),
                         {"day": 9, "open_exposures": 1, "overdue": 1, "exploited_open": 1,
                          "risk": 3 * 95 * 10 * 5})
        # the unqualified summary is still the latest day
        self.assertEqual(self.ok(self.s.get("/summary", OPS))["day"], 11)

    def test_changes_and_scans_in_the_deployment_record(self):
        self.scan("d1", 2, ("libz", "1.0.0"))
        self.ok(self.s.post("/deployments/d1/changes", {"day": 4, "criticality": 5,
                                                         "windows": [1, 2]}, OPS))
        self.scan("d1", 6, ("libz", "1.1.0"))
        self.day(8)
        dep = lambda d: self.ok(self.at(d, "/deployments/d1"))["deployment"]  # noqa: E731
        self.assertEqual(dep(0), {"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                  "windows": [0, 3], "packages": [], "last_scan_day": None})
        self.assertEqual((dep(3)["criticality"], dep(3)["last_scan_day"],
                          dep(3)["packages"][0]["version"]), (3, 2, "1.0.0"))
        self.assertEqual((dep(4)["criticality"], dep(4)["windows"], dep(4)["last_scan_day"]),
                         (5, [1, 2], 2))
        self.assertEqual((dep(6)["last_scan_day"], dep(6)["packages"][0]["version"]),
                         (6, "1.1.0"))
        self.assertEqual(dep(8), self.ok(self.s.get("/deployments/d1", OPS))["deployment"])
        self.adv("A1", "libz", "1.0.0", "1.5.0", sev=50, day=8)
        # weights use the criticality of the day asked about
        self.assertEqual(self.ok(self.at(8, "/summary"))["risk"], 5 * 50)

    def test_an_advisory_published_later_is_not_there(self):
        self.scan("d1", 0, ("libz", "1.0.0"))
        self.day(2)
        self.adv("A1", "libz", "1.0.0", "1.2.0", day=3)
        self.assertEqual(self.ok(self.at(2))["exposures"], [])
        self.assertEqual(len(self.ok(self.at(3))["exposures"]), 1)
        self.assertEqual(self.ok(self.at(3))["exposures"][0]["opened_day"], 3)

    def test_via_as_it_was(self):
        self.ok(self.rel("api", "1.0.0", [req("libz")], day=1), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0", day=1)
        self.scan("d1", 1, ("libz", "1.0.0"))
        self.scan("d1", 3, ("libz", "1.0.0"), ("api", "1.0.0"))
        self.day(4)
        self.assertEqual(self.ok(self.at(2))["exposures"][0]["via"], ["libz"])
        self.assertEqual(self.ok(self.at(3))["exposures"][0]["via"], ["api"])
        self.assertEqual(self.ok(self.at(4))["exposures"][0]["via"], ["api"])

    def test_filters_and_paging_apply(self):
        for n, dep in enumerate(("d1", "d2", "d3")):
            self.scan(dep, 1, ("libz", "1.0.0"))
        self.adv("A1", "libz", "1.0.0", "1.2.0", day=2)
        self.adv("A2", "libz", "1.0.0", "1.1.0", day=2)
        self.ok(self.rel("hz", "1.0", eco="heron", day=2), 201)
        self.adv("A3", "hz", None, "2.0", eco="heron", day=3)
        self.scan("d2", 3, ("libz", "1.0.0"), ("heron", "hz", "1.0"))
        self.day(4)
        full = self.ok(self.at(4, extra="&limit=500"))["exposures"]
        self.assertEqual(len(full), 7)
        self.assertEqual(self.ok(self.at(4, extra="&ecosystem=heron"))["exposures"],
                         [r for r in full if r["ecosystem"] == "heron"])
        self.assertEqual(self.ok(self.at(4, extra="&deployment_id=d2"))["exposures"],
                         [r for r in full if r["deployment_id"] == "d2"])
        self.assertEqual([r["deployment_id"] for r in self.ok(
            self.at(4, token="t2-tok", extra="&limit=500"))["exposures"]], ["d3", "d3"])
        got, after = [], ""
        while True:
            page = self.ok(self.at(4, extra=f"&limit=3{after}"))
            got += page["exposures"]
            if not page["has_more"]:
                break
            last = page["exposures"][-1]
            after = f"&after={last['deployment_id']}/{last['advisory_id']}"
        self.assertEqual(got, full)
        # an earlier day sees fewer
        self.assertEqual(len(self.ok(self.at(2))["exposures"]), 6)
        self.assertEqual(len(self.ok(self.at(1))["exposures"]), 0)
        self.assertEqual(self.ok(self.at(3, extra="&ecosystem=heron"))["exposures"][0][
            "advisory_id"], "A3")

    def test_validation(self):
        self.scan("d1", 0, ("libz", "1.0.0"))
        self.day(5)
        for bad in ("", "x", "-1", "+1", "1.0", "1e1", " 1", "1 ", "6", "99", "٣", "0x1",
                    "1" * 400):
            for path in ("/exposures", "/summary", "/deployments/d1"):
                got = self.s.call("GET", f"{path}?as_of={quote(bad)}", token=OPS)
                self.err(got, 422, "validation_failed")
        for ok_value in ("0", "5", "05"):
            for path in ("/exposures", "/summary", "/deployments/d1"):
                self.assertEqual(self.s.get(f"{path}?as_of={ok_value}", OPS)[0], 200, ok_value)
        self.err(self.s.get("/exposures?as_of=1&as_of=2", OPS), 422, "validation_failed")
        self.err(self.s.get("/summary?as_of=1&as_of=1", OPS), 422, "validation_failed")

    def test_order_of_errors(self):
        self.day(2)
        # token and role first, then ids in the path, then the other parameters
        self.err(self.s.call("GET", "/exposures?as_of=bad"), 401, "unauthenticated")
        self.err(self.s.get("/summary?as_of=bad", "t1-tok"), 403, "forbidden")
        self.err(self.s.get("/deployments/nope?as_of=bad", OPS), 404, "not_found")
        self.err(self.s.get("/deployments/d3?as_of=bad", "t1-tok"), 404, "not_found")
        self.err(self.s.get("/exposures?deployment_id=nope&as_of=bad", OPS), 404, "not_found")
        self.err(self.s.get("/exposures?deployment_id=d3&limit=0&as_of=1", "t1-tok"), 404,
                 "not_found")
        # a bad limit or after is as much a 422 as a bad as_of; whichever comes first is fine
        # but each alone is refused
        self.err(self.s.get("/exposures?limit=0&as_of=1", OPS), 422, "validation_failed")
        self.err(self.s.get("/exposures?after=x&as_of=1", OPS), 422, "validation_failed")
        self.err(self.s.get("/exposures?as_of=bad&limit=1", OPS), 422, "validation_failed")
        self.err(self.s.get("/exposures?as_of=1&ecosystem=nope", OPS), 422, "validation_failed")

    def test_team_scoping(self):
        self.scan("d3", 0, ("libz", "1.0.0"))
        self.adv("A1", "libz", "1.0.0", "1.2.0", day=1)
        self.assertEqual(self.ok(self.at(1, token="t1-tok"))["exposures"], [])
        self.assertEqual(len(self.ok(self.at(1, token="t2-tok"))["exposures"]), 1)
        self.err(self.at(1, "/deployments/d3", token="t1-tok"), 404, "not_found")
        self.assertEqual(self.at(1, "/deployments/d3", token="t2-tok")[0], 200)
        self.err(self.at(1, "/summary", token="t2-tok"), 403, "forbidden")

    def test_stale_and_refused_requests_leave_no_trace(self):
        self.scan("d1", 2, ("libz", "1.0.0"))
        self.err(self.s.post("/deployments/d1/scans", {"day": 1, "packages": [
            {"package": "libz", "version": "1.1.0"}]}, SCANNER), 409, "stale_time")
        self.err(self.s.post("/deployments/d1/scans", {"day": 3, "packages": [
            {"package": "libz", "version": "9.9.9"}]}, SCANNER), 409, "unknown_release")
        self.assertEqual(self.ok(self.at(2, "/deployments/d1"))["deployment"][
            "packages"][0]["version"], "1.0.0")
        self.assertEqual(self.s.get("/summary?as_of=3", OPS)[0], 422)   # day 3 never accepted


class AfterStageTwoImport(Stage3Base):
    def test_floor(self):
        old = StageTwo()
        self.addCleanup(old.stop)
        populate(self, old)
        _, doc = old.call("GET", "/_test/export")
        floor = doc["state"]["day"]
        self.assertGreater(floor, 0)
        self.assertEqual(self.s.call("POST", "/_test/import", doc)[0], 204)
        for path in ("/exposures", "/summary", "/deployments/d1"):
            for day in range(floor):
                self.err(self.s.get(f"{path}?as_of={day}", OPS), 422, "validation_failed")
            self.assertEqual(self.s.get(f"{path}?as_of={floor}", OPS)[0], 200)
        self.assertEqual(self.s.get(f"/summary?as_of={floor}", OPS),
                         old.get("/summary", OPS))
        self.assertEqual(self.s.get(f"/deployments/d2?as_of={floor}", OPS),
                         old.get("/deployments/d2", OPS))
        # the quarter goes on from the import and the past from there is kept
        self.scan("d1", floor + 1, ("libz", "1.2.0"))
        self.assertEqual(self.ok(self.s.get(f"/exposures?as_of={floor}", OPS))[
            "exposures"] != [], True)
        before = self.s.get(f"/exposures?as_of={floor}", OPS)
        self.s.restart()
        self.assertEqual(self.s.get(f"/exposures?as_of={floor}", OPS), before)
        self.err(self.s.get(f"/exposures?as_of={floor - 1}", OPS), 422, "validation_failed")
        self.assertEqual(len(self.ok(self.s.get(f"/exposures?as_of={floor + 1}", OPS))[
            "exposures"]), len(self.ok(self.s.get("/exposures", OPS))["exposures"]))
        # exporting again keeps the floor
        _, again = self.s.call("GET", "/_test/export")
        fresh = Service()
        self.addCleanup(fresh.stop)
        self.assertEqual(fresh.call("POST", "/_test/import", again)[0], 204)
        self.err(fresh.get(f"/summary?as_of={floor - 1}", OPS), 422, "validation_failed")
        self.assertEqual(fresh.get(f"/exposures?as_of={floor}", OPS), before)

    def test_reset_and_stage_3_import_have_floor_zero(self):
        self.ok(self.rel("libz", "1.0.0", day=3), 201)
        self.assertEqual(self.s.get("/summary?as_of=0", OPS)[0], 200)
        _, doc = self.s.call("GET", "/_test/export")
        fresh = Service()
        self.addCleanup(fresh.stop)
        fresh.call("POST", "/_test/import", doc)
        self.assertEqual(fresh.get("/summary?as_of=0", OPS)[0], 200)
        self.assertEqual(fresh.get("/summary?as_of=3", OPS)[0], 200)
        self.err(fresh.get("/summary?as_of=4", OPS), 422, "validation_failed")
        self.s.reset()
        self.err(self.s.get("/summary?as_of=3", OPS), 422, "validation_failed")


class Volume(unittest.TestCase):
    def test_as_of_at_full_volume_is_fast(self):
        rnd = random.Random(3)
        teams = [{"team_id": f"t{i}", "token": f"tk{i}"} for i in range(20)]
        deps = [{"deployment_id": f"d{i:03}", "team_id": f"t{i % 20}", "criticality": 1 + i % 5,
                 "windows": [i % 7]} for i in range(300)]
        st = service_module.State.from_reset({"teams": teams, "deployments": deps,
                                              "feed_token": "f", "scanner_token": "s",
                                              "ops_token": "o"})
        pk = 100
        for p in range(pk):
            for v in range(30):
                st.apply("release", {"package": f"p{p}", "version": f"1.{v}.0", "day": 0,
                                     "requires": []})
        for a in range(600):
            st.apply("advisory", {"advisory_id": f"A{a:03}", "ecosystem": "plain",
                                  "package": f"p{a % pk}", "ranges": [
                                      {"introduced": f"1.{a % 5}.0", "fixed": f"1.{5 + a % 20}.0"}],
                                  "severity": a % 101, "likelihood": a % 1001, "day": 0})
        running = {}
        for day in range(180):
            for i in rnd.sample(range(300), 40 if day else 300):
                packs = running.setdefault(i, {f"p{(i + k) % pk}": rnd.randint(0, 9)
                                               for k in range(30)})
                for name in rnd.sample(sorted(packs), 3):
                    packs[name] = rnd.randint(0, 29)
                st.apply("scan", {"deployment_id": f"d{i:03}", "day": day, "packages": [
                    {"ecosystem": "plain", "package": n, "version": f"1.{v}.0"}
                    for n, v in packs.items()]})
        app = service_module.App.__new__(service_module.App)
        app.st = st
        t = time.time()
        for day in (0, 1, 90, 179):
            summary = st.summary_at(day)
        took = time.time() - t
        self.assertLess(took / 4, 0.6, took)
        self.assertEqual(st.summary_at(179), {**st.summary(), "day": 179})
        t = time.time()
        for day in (5, 100, 179):
            page = app.exposures_at(day, None, None, None, None, 500)
            self.assertEqual(len(page["exposures"]), 500)
        self.assertLess((time.time() - t) / 3, 0.3)
        t = time.time()
        doc = st.dump()
        self.assertLess(time.time() - t, 3)
        self.assertEqual(json.loads(json.dumps(doc))["as_of_floor"], 0)
        t = time.time()
        again = service_module.State.load(json.loads(json.dumps(doc)))
        self.assertLess(time.time() - t, 10)
        self.assertEqual(again.summary_at(90), st.summary_at(90))


if __name__ == "__main__":
    unittest.main()
