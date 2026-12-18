"""Stage-2 black-box tests, written from the stage-2 specification."""
import json
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_service import (A1, APP, FEED, FLEET, OPS, SCANNER, Base, Service,  # noqa: E402
                          free_port)

sys.path.insert(0, os.path.dirname(APP))
import app as service_module  # noqa: E402


def order(eco, text):
    return service_module.vorder(eco, text)


class Comparators(unittest.TestCase):
    """Version vectors worked out by hand from the spec's rules."""

    def newer(self, eco, older, newer):
        a, b = order(eco, older), order(eco, newer)
        self.assertIsNotNone(a, older)
        self.assertIsNotNone(b, newer)
        self.assertLess(a, b, f"{older} < {newer}")

    def same(self, eco, a, b):
        self.assertEqual(order(eco, a), order(eco, b), f"{a} == {b}")

    def bad(self, eco, *texts):
        for t in texts:
            self.assertIsNone(order(eco, t), f"{eco}: {t!r} should be invalid")

    def test_plain(self):
        self.newer("plain", "1.9.0", "1.10.0")
        self.bad("plain", "1.0", "1.0.0-rc1", "01.0.0", "1.0.0.0", "1234567890.0.0", "")

    def test_wren(self):
        w = "wren"
        chain = ["1.0.0-alpha", "1.0.0-alpha.beta", "1.0.0-alpha.1", "1.0.0-beta",
                 "1.0.0-beta.2", "1.0.0-beta.11", "1.0.0-rc.1", "1.0.0", "1.0.1"]
        for a, b in zip(chain, chain[1:]):
            self.newer(w, a, b)
        self.newer(w, "1.0.0-alpha", "1.0.0-1")          # numeric is newer than alphanumeric
        self.newer(w, "1.0.0-a.b", "1.0.0-a.1")
        self.newer(w, "1.0.0-rc.2", "1.0.0-rc.10")        # numeric as numbers
        self.newer(w, "1.0.0-rc", "1.0.0-rc.1")           # a prefix is older
        self.newer(w, "1.0.0-rc.1", "1.0.0-rc.1.0")
        self.newer(w, "1.0.0-RC", "1.0.0-rc")             # strings: uppercase first
        self.same(w, "1.4.0+exp.7", "1.4.0")
        self.same(w, "1.4.0-rc.2+a", "1.4.0-rc.2+b")
        self.same(w, "1.0.0+001", "1.0.0+1")
        self.bad(w, "1.0", "1.0.0-", "1.0.0-a..b", "1.0.0-01", "1.0.0-1234567890", "1.0.0+",
                 "1.0.0+a..b", "01.0.0", "1.0.0-a_b", "1.0.0 ", "v1.0.0", "1.0.0-rc.01",
                 "1.0.0+x+y")
        self.assertIsNotNone(order(w, "1.0.0-0a"))        # alphanumeric: letters with digits
        self.assertIsNotNone(order(w, "1.0.0-0"))
        self.assertIsNotNone(order(w, "1.0.0+01"))        # metadata is not checked as numbers

    def test_heron(self):
        h = "heron"
        chain = ["1.0.dev0", "1.0.dev1", "1.0a0", "1.0a1", "1.0b0", "1.0rc0", "1.0rc1", "1.0",
                 "1.0.post0", "1.0.post2", "1.0.1.dev0", "1.0.1"]
        for a, b in zip(chain, chain[1:]):
            self.newer(h, a, b)
        self.same(h, "2.0", "2.0.0")
        self.same(h, "2", "2.0.0.0.0")
        self.same(h, "0!2.0", "2.0")
        self.same(h, "2.0a1", "2.0.0a1")
        self.same(h, "2.0.post0", "2.0.0.post00".replace("00", "0"))
        self.newer(h, "9.9", "1!0.1")
        self.newer(h, "1.9", "1.10")
        self.newer(h, "1.0.0.0.1", "1.0.0.0.2")
        self.bad(h, "", "1.", ".1", "1.0.0.0.0.0", "1.0c1", "1.0rc", "1.0.post", "1.0a",
                 "1.0-1", "1.0.dev0.post1", "1.0a1b2", "1!", "!1", "01.0", "1.00", "1.0.rc1",
                 "1.0a01", "1!2!3", "v1.0", "1.0 ", "1.0.0.0.0.0.1")
        self.assertIsNotNone(order(h, "1.0.0.0.0"))

    def test_crane(self):
        c = "crane"
        self.newer(c, "1.0~rc1-1", "1.0-1")
        self.newer(c, "1.0~~", "1.0~")
        self.newer(c, "1.0~", "1.0")
        self.newer(c, "1.0", "1.0a")
        self.newer(c, "1.0a", "1.0.")
        self.newer(c, "1.0.", "1.0+")
        self.newer(c, "1.0Z", "1.0a")                     # letters as strings
        self.newer(c, "1.9", "1.10")
        self.newer(c, "1.0-1", "1.0-2")
        self.newer(c, "1.0-9", "1.0-10")
        self.newer(c, "1.0-1", "1.0-1a")
        self.newer(c, "1.0", "1.0-1")                     # no revision is revision 0
        self.newer(c, "1:0.1", "2:0.1")
        self.newer(c, "5.0", "1:0.1")
        self.same(c, "1.0", "1.0-0")
        self.same(c, "1.01", "1.1")
        self.same(c, "1.0-00", "1.0")
        self.same(c, "0:1.0", "1.0")
        self.same(c, "1.0-1", "1.0-001")
        self.same(c, "1.00a", "1.0a")
        self.newer(c, "1.0+dfsg", "1.0+dfsg.1")
        self.newer(c, "2:0.9~rc1-1", "2:0.9-1")
        self.newer(c, "1.2", "1.2-3")
        self.bad(c, "", "a.1", "~1", "1.0-", "1.0-1-2", "1.0 1", "1.0_1", "01:1.0", "1:",
                 ":1.0", "1.0-a_b", "1234567890", "1.1234567890", "1.0-1234567890",
                 "1:1:1", "1.0:1")
        self.assertIsNotNone(order(c, "1.123456789"))

    def test_length_and_text(self):
        self.assertIsNotNone(order("crane", "1" + "." * 63))
        self.bad("crane", "1" + "." * 64)
        self.bad("plain", "1.0.0\n")
        self.bad("heron", "１.0")


FIELDS = ("ecosystem", "package", "version")


class Ecosystems(Base):
    def rel(self, eco, pkg, ver, day=0, **extra):
        body = {"package": pkg, "version": ver, "day": day, **extra}
        if eco is not None:
            body["ecosystem"] = eco
        return self.s.post("/releases", body, FEED)

    def scan(self, dep, day, *running):
        return self.s.post(f"/deployments/{dep}/scans", {"day": day, "packages": [
            {"ecosystem": e, "package": p, "version": v} for e, p, v in running]}, SCANNER)

    def adv(self, aid, eco, pkg, ranges, sev=75, day=0, **extra):
        body = {"advisory_id": aid, "package": pkg, "ranges": ranges, "severity": sev,
                "likelihood": 100, "day": day, **extra}
        if eco is not None:
            body["ecosystem"] = eco
        return self.s.post("/advisories", body, FEED)

    def test_records_carry_their_ecosystem(self):
        got = self.ok(self.rel("heron", "libz", "2.0"), 201)
        self.assertEqual(got, {"release": {"ecosystem": "heron", "package": "libz",
                                           "version": "2.0", "day": 0, "requires": []}})
        got = self.ok(self.rel(None, "libz", "1.0.0"), 201)
        self.assertEqual(got["release"]["ecosystem"], "plain")
        adv = self.ok(self.adv("A1", "heron", "libz", [{"introduced": None, "fixed": "2.1"}]),
                      201)["advisory"]
        self.assertEqual((adv["ecosystem"], adv["package"]), ("heron", "libz"))
        self.assertEqual(self.ok(self.s.get("/advisories/A1", OPS))["advisory"], adv)
        self.ok(self.scan("d1", 0, ("heron", "libz", "2.0")))
        row = self.exposures()["exposures"][0]
        self.assertEqual((row["ecosystem"], row["package"], row["version"]),
                         ("heron", "libz", "2.0"))

    def test_unknown_ecosystem_and_bad_versions(self):
        for eco in ("pip", "", "Plain", None, 1, ["plain"]):
            self.err(self.rel(eco, "libz", "1.0.0"), 422, "validation_failed") \
                if eco is not None else None
        self.err(self.s.post("/releases", {"ecosystem": None, "package": "a", "version": "1.0.0",
                                           "day": 0}, FEED), 422, "validation_failed")
        self.err(self.rel("wren", "libz", "1.0"), 422, "validation_failed")
        self.err(self.rel("heron", "libz", "1.0.0.0.0.0"), 422, "validation_failed")
        self.err(self.rel("crane", "libz", "1" + "." * 64), 422, "validation_failed")
        self.err(self.adv("A1", "heron", "libz", [{"introduced": None, "fixed": "1.0.0.0.0.0"}]),
                 422, "validation_failed")
        self.err(self.adv("A1", "heron", "libz", [{"introduced": "2.0", "fixed": "2.0.0"}]),
                 422, "validation_failed")       # the same version is not older
        self.err(self.adv("A1", "wren", "libz", [{"introduced": "1.0.0", "fixed": "1.0.0+b"}]),
                 422, "validation_failed")
        self.err(self.scan("d1", 0, ("pip", "libz", "1.0.0")), 422, "validation_failed")
        self.err(self.scan("d1", 0, ("wren", "libz", "1.0.0-01")), 422, "validation_failed")

    def test_two_packages_named_alike(self):
        self.ok(self.rel("wren", "libz", "1.0.0"), 201)
        self.ok(self.rel("crane", "libz", "1.0.0"), 201)
        self.ok(self.rel(None, "libz", "1.0.0"), 201)
        self.err(self.rel("wren", "libz", "1.0.0+b2"), 409, "already_released")
        self.ok(self.adv("A1", "wren", "libz", [{"introduced": None, "fixed": None}]), 201)
        self.ok(self.scan("d1", 0, ("wren", "libz", "1.0.0"), ("crane", "libz", "1.0.0"),
                          ("plain", "libz", "1.0.0")))
        rows = self.exposures()["exposures"]
        self.assertEqual([(r["ecosystem"], r["package"]) for r in rows], [("wren", "libz")])
        dep = self.ok(self.s.get("/deployments/d1", OPS))["deployment"]
        self.assertEqual([(p["ecosystem"], p["package"]) for p in dep["packages"]],
                         [("crane", "libz"), ("plain", "libz"), ("wren", "libz")])
        # the same package twice in one scan, however written
        self.ok(self.rel("heron", "libz", "2.0"), 201)
        self.err(self.scan("d1", 0, ("heron", "libz", "2.0"), ("heron", "libz", "2.0.0")),
                 200 and 422, "validation_failed")
        self.err(self.scan("d1", 0, ("heron", "libz", "3.0")), 409, "unknown_release")

    def test_versions_kept_as_written_and_same_version(self):
        self.ok(self.rel("heron", "libz", "2.0"), 201)
        self.err(self.rel("heron", "libz", "2.0.0"), 409, "already_released")
        got = self.ok(self.scan("d1", 0, ("heron", "libz", "2.0.0")))
        self.assertEqual(got["deployment"]["packages"][0]["version"], "2.0.0")
        self.ok(self.adv("A1", "heron", "libz", [{"introduced": "2.0.0.0", "fixed": "2.1"}]),
                201)
        self.assertEqual(self.exposures()["exposures"][0]["version"], "2.0.0")
        self.ok(self.scan("d1", 1, ("heron", "libz", "2")))     # still the same exposure
        row = self.exposures()["exposures"][0]
        self.assertEqual((row["version"], row["opened_day"]), ("2", 0))
        got = self.s.post("/advisories", {"advisory_id": "A2", "ecosystem": "heron",
                                          "package": "libz", "severity": 1, "likelihood": 1,
                                          "day": 1, "ranges": [{"introduced": "1.0",
                                                                 "fixed": "3.0.0"}]}, FEED)
        self.assertEqual(got[1]["advisory"]["ranges"], [{"introduced": "1.0", "fixed": "3.0.0"}])

    def test_range_bounds_use_the_advisory_ecosystem(self):
        for v in ("1.0~rc1-1", "1.0-1", "1.0"):
            self.ok(self.rel("crane", "libq", v), 201)
        self.ok(self.adv("A1", "crane", "libq", [{"introduced": None, "fixed": "1.0-1"}]), 201)
        self.ok(self.scan("d1", 0, ("crane", "libq", "1.0~rc1-1")))
        self.ok(self.scan("d2", 0, ("crane", "libq", "1.0-1")))
        self.ok(self.scan("d3", 0, ("crane", "libq", "1.0")))
        # 1.0 has revision 0, so it is older than 1.0-1: d3 is exposed too
        self.assertEqual([r["deployment_id"] for r in self.exposures()["exposures"]],
                         ["d1", "d3"])

    def test_exposure_filter(self):
        self.ok(self.rel("wren", "a", "1.0.0"), 201)
        self.ok(self.rel("crane", "a", "1.0"), 201)
        self.ok(self.adv("A1", "wren", "a", [{"introduced": None, "fixed": None}]), 201)
        self.ok(self.adv("A2", "crane", "a", [{"introduced": None, "fixed": None}]), 201)
        self.ok(self.scan("d1", 0, ("wren", "a", "1.0.0"), ("crane", "a", "1.0")))
        self.assertEqual(len(self.exposures()["exposures"]), 2)
        got = self.exposures(query="?ecosystem=crane")["exposures"]
        self.assertEqual([r["advisory_id"] for r in got], ["A2"])
        self.assertEqual(self.exposures(query="?ecosystem=plain")["exposures"], [])
        self.assertFalse(self.exposures(query="?ecosystem=wren&limit=1")["has_more"])
        for q in ("?ecosystem=pip", "?ecosystem=", "?ecosystem=Wren"):
            self.err(self.s.get("/exposures" + q, OPS), 422, "validation_failed")
        self.assertEqual(len(self.exposures("t1-tok", "?ecosystem=wren")["exposures"]), 1)


class Plans(Ecosystems):
    def plan(self, day, slots):
        return self.ok(self.s.post("/plans", {"day": day, "slots": slots}, OPS), 201)["plan"]

    def fleet_on(self, eco, pkg, running, deps=("d1", "d2", "d3")):
        for d in deps:
            self.ok(self.scan(d, 0, (eco, pkg, running)))

    def setup_shared(self, eco):
        old, new = ("1.0.0", "1.1.0") if eco in ("plain", "wren") else ("1.0", "1.1")
        for v in (old, new):
            self.ok(self.rel(eco, "libz", v), 201)
        self.ok(self.adv("A1", eco, "libz", [{"introduced": None, "fixed": new}]), 201)
        self.fleet_on(eco, "libz", old)
        return new

    def test_one_slot_covers_many_deployments_of_non_plain_packages(self):
        everyday = list(range(7))
        fleet = dict(FLEET, deployments=[
            {"deployment_id": d, "team_id": "t1", "criticality": 2, "windows": everyday}
            for d in ("d1", "d2", "d3")])
        for eco in ("wren", "heron", "crane"):
            self.s.reset(fleet)
            new = self.setup_shared(eco)
            up = self.plan(0, 1)["upgrades"]
            self.assertEqual(sorted(u["deployment_id"] for u in up), ["d1", "d2", "d3"], eco)
            self.assertTrue(all(u["version"] == new and u["ecosystem"] == eco for u in up))

    def test_plain_upgrades_take_one_slot_each(self):
        self.setup_shared("plain")
        self.assertEqual(len(self.plan(0, 2)["upgrades"]), 2)

    def test_slots_are_counted_by_package_and_version(self):
        # two packages, one slot each: two slots carry both; one slot carries one package
        for pkg in ("liba", "libb"):
            for v in ("1.0", "1.1"):
                self.ok(self.rel("heron", pkg, v), 201)
            self.ok(self.adv(f"A-{pkg}", "heron", pkg, [{"introduced": None, "fixed": "1.1"}]),
                    201)
        for d in ("d1", "d2"):
            self.ok(self.scan(d, 0, ("heron", "liba", "1.0"), ("heron", "libb", "1.0")))
        up = self.plan(0, 2)["upgrades"]
        self.assertEqual(len(up), 4)
        self.s.reset()
        for pkg in ("liba", "libb"):
            for v in ("1.0", "1.1"):
                self.ok(self.rel("heron", pkg, v), 201)
            self.ok(self.adv(f"A-{pkg}", "heron", pkg, [{"introduced": None, "fixed": "1.1"}]),
                    201)
        for d in ("d1", "d2"):
            self.ok(self.scan(d, 0, ("heron", "liba", "1.0"), ("heron", "libb", "1.0")))
        up = self.plan(0, 1)["upgrades"]
        self.assertEqual(len({u["package"] for u in up}), 1)
        self.assertEqual(len(up), 2)

    def test_two_versions_of_a_package_take_two_slots(self):
        for v in ("1.0", "1.1", "1.2"):
            self.ok(self.rel("heron", "libz", v), 201)
        self.ok(self.adv("A1", "heron", "libz", [{"introduced": None, "fixed": "1.1"}]), 201)
        self.ok(self.adv("A2", "heron", "libz", [{"introduced": "1.1", "fixed": "1.2"}]), 201)
        self.ok(self.scan("d1", 0, ("heron", "libz", "1.0")))
        self.ok(self.scan("d2", 0, ("heron", "libz", "1.1")))
        up = self.plan(0, 5)["upgrades"]
        self.assertEqual({(u["deployment_id"], u["version"]) for u in up},
                         {("d1", "1.2"), ("d2", "1.2")})

    def test_the_upgrade_names_the_release_as_released(self):
        self.ok(self.rel("heron", "libz", "1.0"), 201)
        self.ok(self.rel("heron", "libz", "2.0"), 201)
        self.ok(self.adv("A1", "heron", "libz", [{"introduced": None, "fixed": "2.0.0"}]), 201)
        self.ok(self.scan("d1", 0, ("heron", "libz", "1.0.0")))
        self.assertEqual(self.plan(0, 1)["upgrades"], [
            {"deployment_id": "d1", "ecosystem": "heron", "package": "libz", "version": "2.0"}])

    def test_a_slot_taken_twice_in_the_search_is_charged_once(self):
        """Phase 1 takes (P, 1.1) for d1; d2 only closes there at a loss and joins in phase 2
        on the same slot, which must not use up the second slot that Q needs."""
        everyday = list(range(7))
        self.s.reset(dict(FLEET, deployments=[
            {"deployment_id": d, "team_id": "t1", "criticality": 1, "windows": everyday}
            for d in ("d1", "d2", "d3")]))
        for pkg, versions in (("libp", ("1.0", "1.0.5", "1.1")), ("libq", ("1.0", "1.1"))):
            for v in versions:
                self.ok(self.rel("heron", pkg, v), 201)

        def adv(aid, pkg, low, high, sev):
            body = {"advisory_id": aid, "ecosystem": "heron", "package": pkg, "severity": sev,
                    "likelihood": 0, "day": 0, "ranges": [{"introduced": low, "fixed": high}]}
            self.ok(self.s.post("/advisories", body, FEED), 201)
        self.ok(self.scan("d1", 0, ("heron", "libp", "1.0.5")))
        self.ok(self.scan("d2", 0, ("heron", "libp", "1.0")))
        self.ok(self.scan("d3", 0, ("heron", "libq", "1.0")))
        adv("A1", "libp", None, "1.1", 10)
        adv("B", "libp", "1.0.5", None, 20)
        adv("QA", "libq", None, "1.1", 10)
        adv("QB", "libq", "1.1", None, 90)
        up = self.plan(0, 2)["upgrades"]
        self.assertEqual([(u["deployment_id"], u["package"], u["version"]) for u in up],
                         [("d1", "libp", "1.1"), ("d2", "libp", "1.1"), ("d3", "libq", "1.1")])

    def test_yank(self):
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            self.ok(self.rel("wren", "libz", v), 201)
        self.ok(self.adv("A1", "wren", "libz", [{"introduced": None, "fixed": "1.1.0"}]), 201)
        self.ok(self.scan("d2", 0, ("wren", "libz", "1.0.0")))
        got = self.s.post("/yanks", {"ecosystem": "wren", "package": "libz",
                                     "version": "1.1.0+build", "day": 0}, FEED)
        self.assertEqual(got, (200, {"yank": {"ecosystem": "wren", "package": "libz",
                                              "version": "1.1.0", "day": 0}}))
        self.err(self.s.post("/yanks", {"ecosystem": "wren", "package": "libz",
                                        "version": "1.1.0", "day": 0}, FEED), 409,
                 "already_yanked")
        self.err(self.s.post("/yanks", {"ecosystem": "wren", "package": "libz",
                                        "version": "9.9.9", "day": 0}, FEED), 409,
                 "unknown_release")
        self.err(self.s.post("/yanks", {"package": "libz", "version": "1.1.0", "day": 0}, FEED),
                 409, "unknown_release")      # plain libz is another package
        self.err(self.s.post("/yanks", {"package": "libz", "version": "x", "day": 0}, FEED),
                 422, "validation_failed")
        self.err(self.s.post("/yanks", {"package": "libz", "version": "1.1.0", "day": 0}, OPS),
                 403, "forbidden")
        self.assertEqual([u["version"] for u in self.plan(0, 3)["upgrades"]], ["1.2.0"])
        # a scan may still report the yanked release
        self.ok(self.scan("d2", 1, ("wren", "libz", "1.1.0")))
        # yanking the only closing release leaves nothing to plan
        self.ok(self.s.post("/yanks", {"ecosystem": "wren", "package": "libz",
                                       "version": "1.2.0", "day": 1}, FEED))
        self.ok(self.scan("d2", 1, ("wren", "libz", "1.0.0")))
        self.assertEqual(self.plan(1, 3)["upgrades"], [])

    def test_freeze(self):
        self.libz_plain()
        body = {"deployment_id": "d1", "from": 0, "until": 3, "day": 0}
        self.assertEqual(self.s.post("/freezes", body, "t1-tok"), (201, {"freeze": body}))
        self.assertEqual(self.s.post("/freezes", dict(body, deployment_id="d2"), OPS)[0], 201)
        self.err(self.s.post("/freezes", dict(body, deployment_id="d3"), "t1-tok"), 404,
                 "not_found")
        self.err(self.s.post("/freezes", dict(body, deployment_id="zz"), OPS), 404, "not_found")
        for bad in (dict(body, **{"from": -1}), dict(body, until=-1), dict(body, day=1),
                    dict(body, until=0, **{"from": 1}), dict(body, x=1),
                    {k: v for k, v in body.items() if k != "until"}):
            self.err(self.s.post("/freezes", bad, OPS), 422, "validation_failed")
        self.err(self.s.call("POST", "/freezes", dict(body, deployment_id="zz"), OPS), 422,
                 "validation_failed")                # a missing key is checked before the 404
        self.err(self.s.post("/freezes", body, FEED), 403, "forbidden")
        self.err(self.s.post("/freezes", body, SCANNER), 403, "forbidden")
        self.assertEqual(self.plan(0, 9)["upgrades"], [])       # d1 frozen, d2 frozen
        self.assertEqual(len(self.plan(3, 9)["upgrades"]), 0)   # still frozen on day 3
        self.s.post("/freezes", {"deployment_id": "d1", "from": 10, "until": 10, "day": 3}, OPS)
        self.assertEqual(sorted(u["deployment_id"] for u in self.plan(7, 9)["upgrades"]),
                         ["d1", "d2"])                          # both free on day 7
        self.assertEqual([u["deployment_id"] for u in self.plan(10, 9)["upgrades"]],
                         ["d2"])                                # d1 is in a window but frozen

    def libz_plain(self):
        for v in ("1.0.0", "1.2.0"):
            self.ok(self.rel("plain", "libz", v), 201)
        self.ok(self.adv("A1", "plain", "libz", [{"introduced": "1.0.0", "fixed": "1.2.0"}]), 201)
        self.ok(self.scan("d1", 0, ("plain", "libz", "1.0.0")))
        self.ok(self.scan("d2", 0, ("plain", "libz", "1.0.0")))

    def test_freeze_is_idempotent_and_ordered(self):
        body = {"deployment_id": "d1", "from": 2, "until": 4, "day": 1}
        first = self.s.call("POST", "/freezes", body, "t1-tok", "fk")
        self.assertEqual(self.s.call("POST", "/freezes", body, "t1-tok", "fk"), first)
        self.err(self.s.call("POST", "/freezes", dict(body, until=5), "t1-tok", "fk"), 409,
                 "idempotency_key_reuse")
        self.err(self.s.call("POST", "/freezes", body, "t1-tok"), 422, "validation_failed")
        self.ok(self.release_plain(5), 201)
        self.err(self.s.post("/freezes", body, OPS), 409, "stale_time")
        self.assertEqual(self.s.call("POST", "/freezes", body, "t1-tok", "fk"), first)

    def release_plain(self, day):
        return self.s.post("/releases", {"package": "p", "version": "1.0.0", "day": day}, FEED)

    def test_freeze_through_export_and_restart(self):
        self.libz_plain()
        self.ok(self.s.post("/freezes", {"deployment_id": "d1", "from": 0, "until": 0,
                                         "day": 0}, OPS), 201)
        self.ok(self.s.post("/yanks", {"package": "libz", "version": "1.2.0", "day": 0}, FEED))
        self.s.restart()
        self.assertEqual(self.plan(0, 5)["upgrades"], [
            {"deployment_id": "d2", "ecosystem": "plain", "package": "libz", "version": "1.2.0"}]
            if False else [])       # 1.2.0 is yanked: nothing closes
        _, doc = self.s.call("GET", "/_test/export")
        fresh = Service()
        self.addCleanup(fresh.stop)
        self.assertEqual(fresh.call("POST", "/_test/import", doc)[0], 204)
        self.assertEqual(fresh.call("POST", "/yanks", {"package": "libz", "version": "1.2.0",
                                                       "day": 1}, FEED, "y")[0], 409)
        self.assertEqual(fresh.post("/freezes", {"deployment_id": "d3", "from": 1, "until": 1,
                                                 "day": 1}, "t2-tok")[0], 201)


def stage1_service():
    """A running stage-1 service (the sibling folder), or None when it is not there."""
    path = os.path.join(os.path.dirname(APP), "..", "stage-1", "app.py")
    return path if os.path.exists(path) else None


@unittest.skipUnless(stage1_service(), "stage-1 folder not found")
class Upgrade(unittest.TestCase):
    def test_a_stage_one_export_continues(self):
        import tempfile
        import shutil
        data, port = tempfile.mkdtemp(), free_port()
        env = dict(os.environ, PORT=str(port), DATA_DIR=data)
        proc = subprocess.Popen([sys.executable, stage1_service()], env=env)
        old = Service.__new__(Service)
        old.port, old.keys = port, 0
        new = Service()
        self.addCleanup(new.stop)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), shutil.rmtree(data, True)))
        import time
        for _ in range(100):
            try:
                if old.call("GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.1)
        old.reset()
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            old.post("/releases", {"package": "libz", "version": v, "day": 0}, FEED)
        old.post("/advisories", A1, FEED)
        old.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, SCANNER)
        first = old.call("POST", "/releases", {"package": "libq", "version": "2.0.0", "day": 1},
                         FEED, "k-old")
        plan = old.call("POST", "/plans", {"day": 3, "slots": 2}, OPS, "k-plan")
        self.assertEqual(plan[0], 201)
        status, doc = old.call("GET", "/_test/export")
        self.assertEqual(status, 200)
        self.assertEqual(new.call("POST", "/_test/import", doc)[0], 204)
        # responses completed before the export are repeated exactly
        self.assertEqual(new.call("POST", "/releases", {"package": "libq", "version": "2.0.0",
                                                        "day": 1}, FEED, "k-old"), first)
        self.assertEqual(new.call("POST", "/plans", {"day": 3, "slots": 2}, OPS, "k-plan"), plan)
        self.assertEqual(new.call("POST", "/plans", {"day": 3, "slots": 1}, OPS, "u-2")[1]
                         ["error"]["code"], "already_planned")
        rows = new.get("/exposures", OPS)[1]["exposures"]
        self.assertEqual([(r["deployment_id"], r["ecosystem"], r["package"], r["version"],
                           r["opened_day"], r["fix_by"]) for r in rows],
                         [("d1", "plain", "libz", "1.0.0", 0, 30)])
        self.assertEqual(new.get("/summary", OPS)[1]["day"], 3)
        dep = new.get("/deployments/d1", OPS)[1]["deployment"]
        self.assertEqual(dep["packages"], [{"ecosystem": "plain", "package": "libz",
                                            "version": "1.0.0"}])
        self.assertEqual(new.call("POST", "/releases", {"package": "libq", "version": "2.0.0",
                                                        "day": 4}, FEED, "u-3")[1]
                         ["error"]["code"], "already_released")
        self.assertEqual(new.call("POST", "/releases", {"package": "libq", "version": "2.1.0",
                                                        "day": 2}, FEED, "u-4")[1]
                         ["error"]["code"], "stale_time")
        self.assertEqual(new.post("/deployments/d1/scans", {"day": 4, "packages": [
            {"ecosystem": "plain", "package": "libz", "version": "1.2.0"}]}, SCANNER)[0], 200)
        self.assertEqual(new.get("/exposures", OPS)[1]["exposures"], [])
        # a tampered stage-1 document is refused
        doc["state"]["day"] += 1
        self.assertEqual(new.call("POST", "/_test/import", doc)[0], 422)


class Dashboard(Base):
    def test_page_is_self_contained_and_has_every_testid(self):
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{self.s.port}/dashboard") as r:
            html = r.read().decode()
            self.assertEqual(r.status, 200)
            self.assertTrue(r.headers["Content-Type"].startswith("text/html"))
        self.assertNotRegex(html, r"(src|href)\s*=\s*[\"']?(https?:)?//")
        self.assertNotIn("http://", html.replace("http://www.w3.org", ""))
        self.assertNotIn("https://", html)
        for name in ("dashboard-token", "dashboard-open", "dashboard-refresh", "dashboard-error",
                     "summary-day", "summary-open-exposures", "summary-overdue",
                     "summary-exploited-open", "summary-risk", "exposures-ecosystem",
                     "exposures"):
            self.assertIn(f'data-testid="{name}"', html, name)
        for value in ("", "plain", "wren", "heron", "crane"):
            self.assertIn(f'<option value="{value}"', html)
        self.assertEqual(len(re.findall(r"<option", html)), 5)

    def test_the_page_needs_no_token_and_the_api_still_does(self):
        import urllib.request
        with urllib.request.urlopen(f"http://127.0.0.1:{self.s.port}/dashboard") as r:
            self.assertEqual(r.status, 200)
        self.assertEqual(self.s.call("GET", "/summary")[0], 401)


if __name__ == "__main__":
    unittest.main()
