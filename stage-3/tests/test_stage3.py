"""Stage-3 black-box tests, written from the stage-3 specification: requirements, top-level
packages (`via`) and transfer from stage-1/stage-2 exports."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_service import (A1, APP, FEED, FLEET, OPS, SCANNER, Base, Service)  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(APP)), "..")
STAGE2_APP = os.path.join(ROOT, "stage-2", "app.py")
STAGE1_APP = os.path.join(ROOT, "stage-1", "app.py")


def req(package, introduced=None, fixed=None):
    return {"package": package, "range": {"introduced": introduced, "fixed": fixed}}


class StageTwo(Service):
    app = STAGE2_APP


class StageOne(Service):
    app = STAGE1_APP


class Stage3Base(Base):
    def rel(self, pkg, ver, requires=None, eco=None, day=0):
        body = {"package": pkg, "version": ver, "day": day}
        if requires is not None:
            body["requires"] = requires
        if eco is not None:
            body["ecosystem"] = eco
        return self.s.post("/releases", body, FEED)

    def scan(self, dep, day, *running):
        pk = []
        for r in running:
            eco, name, ver = r if len(r) == 3 else (None, *r)
            p = {"package": name, "version": ver}
            if eco:
                p["ecosystem"] = eco
            pk.append(p)
        return self.ok(self.s.post(f"/deployments/{dep}/scans", {"day": day, "packages": pk},
                                   SCANNER))

    def adv(self, aid, pkg, introduced, fixed, eco=None, sev=75, day=0):
        body = {"advisory_id": aid, "package": pkg, "severity": sev, "likelihood": 100,
                "ranges": [{"introduced": introduced, "fixed": fixed}], "day": day}
        if eco:
            body["ecosystem"] = eco
        return self.ok(self.s.post("/advisories", body, FEED), 201)

    def via(self, dep="d1", adv=None, token=OPS):
        rows = self.ok(self.s.get(f"/exposures?deployment_id={dep}", token))["exposures"]
        return {(r["advisory_id"]): r["via"] for r in rows}


class RequiresValidation(Stage3Base):
    def test_record_always_has_requires(self):
        got = self.ok(self.rel("libz", "1.0.0"), 201)
        self.assertEqual(got["release"]["requires"], [])
        got = self.ok(self.rel("api", "1.0.0", []), 201)
        self.assertEqual(got["release"]["requires"], [])
        r = [req("libz", "1.0.0", "2.0.0"), req("other", None, None), req("x", "1.0.0")]
        got = self.ok(self.rel("api", "2.0.0", r), 201)
        self.assertEqual(got["release"], {"ecosystem": "plain", "package": "api",
                                          "version": "2.0.0", "day": 0, "requires": r})

    def test_limits_and_shape(self):
        ten = [req(f"p{i}", "1.0.0", "2.0.0") for i in range(10)]
        self.ok(self.rel("api", "1.0.0", ten), 201)
        self.err(self.rel("api", "1.1.0", ten + [req("p10")]), 422, "validation_failed")
        self.err(self.s.post("/releases", {"package": "api", "version": "2.0.0", "day": 0,
                                           "requires": None}, FEED), 422, "validation_failed")
        for bad in ({}, "x", 5, [None], ["libz"], [{}], [{"package": "libz"}],
                    [{"range": {"introduced": None, "fixed": None}}],
                    [{"package": "libz", "range": {"introduced": None}}],
                    [{"package": "libz", "range": {"fixed": None}}],
                    [{"package": "libz", "range": None}],
                    [{"package": "libz", "range": []}],
                    [{"package": "libz", "range": {"introduced": None, "fixed": None},
                      "ecosystem": "plain"}],
                    [{"package": "libz", "range": {"introduced": None, "fixed": None},
                      "x": 1}],
                    [{"package": "libz", "range": {"introduced": None, "fixed": None,
                                                   "x": 1}}],
                    [{"package": "Libz", "range": {"introduced": None, "fixed": None}}],
                    [{"package": 5, "range": {"introduced": None, "fixed": None}}]):
            self.err(self.rel("api", "2.0.0", bad), 422, "validation_failed")

    def test_self_and_duplicate(self):
        self.err(self.rel("api", "1.0.0", [req("api")]), 422, "validation_failed")
        self.err(self.rel("api", "1.0.0", [req("libz"), req("libz", "1.0.0", "2.0.0")]),
                 422, "validation_failed")
        # the same name in another ecosystem is still the release's own package name
        self.err(self.rel("api", "1.0.0", [req("api")], eco="heron"), 422, "validation_failed")

    def test_ranges_in_the_ecosystems_order(self):
        for bad in (req("libz", "1.0.0", "1.0.0"), req("libz", "2.0.0", "1.0.0"),
                    req("libz", "1.0", "2.0.0"), req("libz", "1.0.0", "x"),
                    req("libz", "1.0.0-rc1", "2.0.0"), req("libz", "1" * 65 + ".0.0", None)):
            self.err(self.rel("api", "1.0.0", [bad]), 422, "validation_failed")
        self.ok(self.rel("api", "1.0.0", [req("libz", None, None)]), 201)
        self.ok(self.rel("api", "1.1.0", [req("libz", "1.0.0", None)]), 201)
        self.ok(self.rel("api", "1.2.0", [req("libz", None, "3.0.0")]), 201)
        # heron: 2.0 and 2.0.0 are the same version, so the range is empty
        self.err(self.rel("api", "1.0", [req("libz", "2.0", "2.0.0")], eco="heron"),
                 422, "validation_failed")
        self.ok(self.rel("api", "1.0", [req("libz", "2.0rc1", "2.0")], eco="heron"), 201)
        self.err(self.rel("api", "1.1", [req("libz", "1.0.0-x", "2.0.0")], eco="heron"),
                 422, "validation_failed")
        self.ok(self.rel("api", "2.0.0-rc.1", [req("libz", "1.0.0-a", "1.0.0")], eco="wren"),
                201)
        self.ok(self.rel("api", "1.0-1", [req("libz", "1:1.0~a", "1:1.0")], eco="crane"), 201)

    def test_release_checks_before_state(self):
        self.ok(self.rel("api", "1.0.0", [req("libz")]), 201)
        # a refused body is not a release, and a repeat of a version is 409 whatever it requires
        got = self.rel("api", "1.0.0", [req("other", "1.0.0", "2.0.0")])
        self.err(got, 409, "already_released")
        got = self.rel("api", "1.0.0")
        self.err(got, 409, "already_released")
        self.err(self.rel("api", "1.0.0", [req("api")]), 422, "validation_failed")

    def test_idempotency_distinguishes_omitted_from_empty(self):
        body = {"package": "api", "version": "1.0.0", "day": 0}
        first = self.s.call("POST", "/releases", body, FEED, "same")
        self.assertEqual(first[0], 201)
        self.assertEqual(self.s.call("POST", "/releases", body, FEED, "same"), first)
        self.err(self.s.call("POST", "/releases", {**body, "requires": []}, FEED, "same"),
                 409, "idempotency_key_reuse")
        body2 = {**body, "version": "1.1.0", "requires": [req("libz", "1.0.0", "2.0.0")]}
        first = self.s.call("POST", "/releases", body2, FEED, "k2")
        self.assertEqual(first[0], 201)
        self.assertEqual(self.s.call("POST", "/releases", body2, FEED, "k2"), first)
        self.err(self.s.call("POST", "/releases", {**body2, "requires": [
            req("libz", "1.0.0", "2.0.1")]}, FEED, "k2"), 409, "idempotency_key_reuse")
        # a refusal under a key is repeated too
        bad = {**body, "version": "1.2.0", "requires": [req("api")]}
        first = self.s.call("POST", "/releases", bad, FEED, "k3")
        self.assertEqual(first[0], 422)
        self.assertEqual(self.s.call("POST", "/releases", bad, FEED, "k3"), first)


class Via(Stage3Base):
    """The fleet of d1 runs the packages below; A1 is on the libz release it runs."""

    def setUp(self):
        super().setUp()
        self.ok(self.rel("libz", "1.0.0"), 201)

    def test_plain_exposure_is_its_own_top_level(self):
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"))
        self.assertEqual(self.via(), {"A1": ["libz"]})

    def test_followed_up_through_clients_in_package_order(self):
        self.ok(self.rel("worker", "1.0.0", [req("libz", "1.0.0", "2.0.0")]), 201)
        self.ok(self.rel("api", "1.0.0", [req("libz", "1.0.0", "2.0.0")]), 201)
        self.ok(self.rel("lib2", "1.0.0", [req("libz")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("worker", "1.0.0"), ("api", "1.0.0"),
                  ("lib2", "1.0.0"))
        # lib2 requires libz but nothing requires lib2: top-level as well
        self.assertEqual(self.via(), {"A1": ["api", "lib2", "worker"]})

    def test_transitive_and_diamond_without_repeats(self):
        self.ok(self.rel("mid1", "1.0.0", [req("libz")]), 201)
        self.ok(self.rel("mid2", "1.0.0", [req("libz")]), 201)
        self.ok(self.rel("app", "1.0.0", [req("mid1"), req("mid2")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("mid1", "1.0.0"), ("mid2", "1.0.0"),
                  ("app", "1.0.0"))
        self.assertEqual(self.via(), {"A1": ["app"]})

    def test_a_requirement_that_does_not_hold_still_links(self):
        self.ok(self.rel("api", "1.0.0", [req("libz", "5.0.0", "6.0.0")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        self.assertEqual(self.via(), {"A1": ["api"]})

    def test_a_requirement_on_a_package_not_run_is_no_edge(self):
        self.ok(self.rel("api", "1.0.0", [req("libz"), req("ghost")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        self.assertEqual(self.via(), {"A1": ["api"]})
        self.scan("d1", 2, ("libz", "1.0.0"))
        self.assertEqual(self.via(), {"A1": ["libz"]})

    def test_cycle_below_a_top_level_and_cycle_alone(self):
        self.ok(self.rel("a", "1.0.0", [req("b")]), 201)
        self.ok(self.rel("b", "1.0.0", [req("a"), req("libz")]), 201)
        self.ok(self.rel("t", "1.0.0", [req("a")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.adv("A2", "b", "1.0.0", "1.1.0", sev=10)
        self.ok(self.rel("b", "1.1.0"), 201)
        self.ok(self.rel("a", "1.1.0"), 201)
        self.scan("d1", 1, ("libz", "1.0.0"), ("a", "1.0.0"), ("b", "1.0.0"), ("t", "1.0.0"))
        self.assertEqual(self.via(), {"A1": ["t"], "A2": ["t"]})
        # without t, the cycle a <-> b has no top-level package: nothing above it
        self.scan("d1", 2, ("libz", "1.0.0"), ("a", "1.0.0"), ("b", "1.0.0"))
        self.assertEqual(self.via(), {"A1": [], "A2": []})
        self.adv("A3", "a", "1.0.0", "1.1.0", sev=10, day=2)
        self.assertEqual(self.via()["A3"], [])

    def test_rescan_changes_via_but_not_the_clock(self):
        self.ok(self.rel("api", "1.0.0", [req("libz")]), 201)
        self.ok(self.rel("api", "2.0.0"), 201)
        self.ok(self.rel("libz", "1.1.0"), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        before = self.ok(self.s.get("/exposures", OPS))["exposures"][0]
        self.assertEqual(before["via"], ["api"])
        self.scan("d1", 3, ("libz", "1.1.0"), ("api", "2.0.0"))
        after = self.ok(self.s.get("/exposures", OPS))["exposures"][0]
        self.assertEqual((after["via"], after["version"]), (["libz"], "1.1.0"))
        self.assertEqual((after["opened_day"], after["fix_by"]),
                         (before["opened_day"], before["fix_by"]))

    def test_advisory_publication_gets_via_too(self):
        self.ok(self.rel("api", "1.0.0", [req("libz")]), 201)
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        self.adv("A1", "libz", "1.0.0", "1.2.0", day=2)
        self.assertEqual(self.via(), {"A1": ["api"]})

    def test_ecosystems_are_separate_graphs(self):
        for eco in ("heron", "crane"):
            self.ok(self.rel("libz", "1.0", eco=eco), 201)
        self.ok(self.rel("api", "1.0", [req("libz")], eco="heron"), 201)
        self.ok(self.rel("api", "1.0", eco="crane"), 201)
        self.adv("A1", "libz", None, "2.0", eco="heron")
        self.adv("A2", "libz", None, "2.0", eco="crane")
        self.scan("d1", 1, ("heron", "libz", "1.0"), ("heron", "api", "1.0"),
                  ("crane", "libz", "1.0"), ("crane", "api", "1.0"))
        rows = self.ok(self.s.get("/exposures", OPS))["exposures"]
        got = {r["advisory_id"]: (r["ecosystem"], r["via"]) for r in rows}
        # crane's api does not require libz; heron's does
        self.assertEqual(got, {"A1": ("heron", ["api"]), "A2": ("crane", ["libz"])})

    def test_team_view_has_via(self):
        self.ok(self.rel("api", "1.0.0", [req("libz")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        self.assertEqual(self.via(token="t1-tok"), {"A1": ["api"]})
        self.scan("d3", 1, ("libz", "1.0.0"))
        self.assertEqual(self.via("d3", token="t2-tok"), {"A1": ["libz"]})

    def test_yanked_running_release_still_counts(self):
        self.ok(self.rel("api", "1.0.0", [req("libz")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        self.ok(self.s.post("/yanks", {"package": "api", "version": "1.0.0", "day": 2}, FEED))
        self.assertEqual(self.via(), {"A1": ["api"]})


def populate(test, svc):
    """Some history in a service: requirements, exposures, plans, idempotent responses."""
    svc.reset()
    ok = lambda got, st=200: (test.assertEqual(got[0], st, got), got[1])[1]  # noqa: E731
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        ok(svc.post("/releases", {"package": "libz", "version": v, "day": 0}, FEED), 201)
    ok(svc.post("/advisories", A1, FEED), 201)
    ok(svc.post("/deployments/d1/scans", {"day": 1, "packages": [
        {"package": "libz", "version": "1.0.0"}]}, SCANNER))
    ok(svc.post("/deployments/d2/scans", {"day": 2, "packages": [
        {"package": "libz", "version": "1.1.0"}]}, SCANNER))
    ok(svc.post("/advisories/A1/exploited", {"day": 3}, FEED))
    ok(svc.post("/deployments/d1/changes", {"day": 4, "criticality": 5}, OPS))
    ok(svc.post("/plans", {"day": 4, "slots": 3}, OPS, "plankey"), 201)
    ok(svc.post("/freezes", {"deployment_id": "d1", "from": 5, "until": 6, "day": 5}, OPS), 201)
    ok(svc.post("/tokens", {"team_id": "t2", "token": "n2", "day": 5}, OPS))


class Transfer(Stage3Base):
    PATHS = ("/summary", "/exposures", "/deployments/d1", "/deployments/d2",
             "/advisories/A1")

    def same_views(self, a, b):
        for path in self.PATHS:
            self.assertEqual(a.get(path, OPS), b.get(path, OPS), path)

    def test_export_is_stage_3_and_round_trips(self):
        populate(self, self.s)
        self.ok(self.rel("api", "1.0.0", [req("libz", "1.0.0", "2.0.0")], day=6), 201)
        self.scan("d1", 6, ("libz", "1.0.0"), ("api", "1.0.0"))
        status, doc = self.s.call("GET", "/_test/export")
        self.assertEqual((status, doc["format"]), (200, "exposure-state/3"))
        state = doc["state"]
        self.assertEqual(state["as_of_floor"], 0)
        self.assertIn("dep_hist", state)
        self.assertIn("exp_hist", state)
        fresh = Service()
        self.addCleanup(fresh.stop)
        self.assertEqual(fresh.call("POST", "/_test/import", doc)[0], 204)
        self.same_views(fresh, self.s)
        self.assertEqual(fresh.call("GET", "/_test/export"), (200, doc))
        fresh.kill()
        fresh.start()
        self.same_views(fresh, self.s)
        self.assertEqual(fresh.call("GET", "/_test/export"), (200, doc))
        self.assertEqual(fresh.call("POST", "/plans", {"day": 4, "slots": 3}, OPS, "plankey")[0],
                         201)

    def test_requires_and_via_survive_kill_and_import_of_own_export(self):
        self.ok(self.rel("libz", "1.0.0"), 201)
        self.ok(self.rel("api", "1.0.0", [req("libz", "1.0.0", "2.0.0")]), 201)
        self.adv("A1", "libz", "1.0.0", "1.2.0")
        self.scan("d1", 1, ("libz", "1.0.0"), ("api", "1.0.0"))
        want = self.s.get("/exposures", OPS)
        self.s.restart()
        self.assertEqual(self.s.get("/exposures", OPS), want)
        self.assertEqual(want[1]["exposures"][0]["via"], ["api"])
        self.err(self.rel("api", "1.0.0", day=1), 409, "already_released")
        _, doc = self.s.call("GET", "/_test/export")
        self.assertEqual(doc["state"]["releases"]["plain/api"],
                         [["1.0.0", 0, [req("libz", "1.0.0", "2.0.0")]]])
        self.assertEqual(self.s.call("POST", "/_test/import", doc)[0], 204)
        self.s.restart()
        self.assertEqual(self.s.get("/exposures", OPS), want)

    def test_tampered_stage_3_documents_are_refused(self):
        populate(self, self.s)
        _, doc = self.s.call("GET", "/_test/export")
        before = self.s.get("/exposures", OPS)
        import copy
        import hashlib

        def sealed(mutate):
            d = copy.deepcopy(doc)
            mutate(d["state"])
            d["sha256"] = hashlib.sha256(json.dumps(d["state"], sort_keys=True,
                                                     separators=(",", ":")).encode()).hexdigest()
            return d
        cases = [
            lambda s: s.pop("dep_hist"),
            lambda s: s.pop("exp_hist"),
            lambda s: s.pop("as_of_floor"),
            lambda s: s.__setitem__("as_of_floor", s["day"] + 1),
            lambda s: s["dep_hist"].pop("d1"),
            lambda s: s["dep_hist"]["d1"][-1].__setitem__(1, 4),
            lambda s: s["exp_hist"].pop("d1"),
            lambda s: s["releases"]["plain/libz"][0].__setitem__(2, [{"package": "libz"}]),
            lambda s: s["releases"]["plain/libz"][0].pop(),
        ]
        for i, mutate in enumerate(cases):
            self.err(self.s.call("POST", "/_test/import", sealed(mutate)), 422,
                     "validation_failed")
        self.err(self.s.call("POST", "/_test/import", {**doc, "sha256": "0" * 64}), 422,
                 "validation_failed")
        self.assertEqual(self.s.get("/exposures", OPS), before)


class FromStageTwo(Stage3Base):
    def two(self):
        old = StageTwo()
        self.addCleanup(old.stop)
        return old

    def test_stage_2_document_imports(self):
        old = self.two()
        populate(self, old)
        ok = self.ok
        ok(old.post("/releases", {"ecosystem": "heron", "package": "hz", "version": "2.0",
                                  "day": 6}, FEED, "rel6"), 201)
        ok(old.post("/yanks", {"package": "libz", "version": "1.2.0", "day": 6}, FEED, "yk"))
        _, doc = old.call("GET", "/_test/export")
        self.assertEqual(doc["format"], "exposure-state/2")
        status = self.s.call("POST", "/_test/import", doc)
        self.assertEqual(status[0], 204)
        for path in ("/summary", "/deployments/d1", "/deployments/d2", "/advisories/A1"):
            self.assertEqual(self.s.get(path, OPS), old.get(path, OPS), path)
        new = self.ok(self.s.get("/exposures", OPS))["exposures"]
        was = self.ok(old.get("/exposures", OPS))["exposures"]
        self.assertEqual([{k: v for k, v in e.items() if k != "via"} for e in new], was)
        self.assertEqual([e["via"] for e in new], [["libz"], ["libz"]])
        # responses completed before the export repeat exactly as they were
        self.assertEqual(self.s.call("POST", "/releases", {
            "ecosystem": "heron", "package": "hz", "version": "2.0", "day": 6}, FEED, "rel6"),
            (201, {"release": {"ecosystem": "heron", "package": "hz", "version": "2.0",
                               "day": 0 + 6}}))
        self.err(self.s.call("POST", "/releases", {
            "ecosystem": "heron", "package": "hz", "version": "2.0", "day": 6,
            "requires": []}, FEED, "rel6"), 409, "idempotency_key_reuse")
        self.err(self.s.call("POST", "/yanks", {
            "ecosystem": "heron", "package": "hz", "version": "2.0", "day": 6}, FEED, "rel6"),
            409, "idempotency_key_reuse")
        self.assertEqual(self.s.call("POST", "/plans", {"day": 4, "slots": 3}, OPS,
                                     "plankey"), old.call("POST", "/plans", {
                                         "day": 4, "slots": 3}, OPS, "plankey"))
        # imported releases require nothing and new ones can
        again = self.s.call("POST", "/releases", {"package": "libz", "version": "1.0.0",
                                                  "day": 7}, FEED, "fresh-1")
        self.err(again, 409, "already_released")
        self.ok(self.s.call("POST", "/releases", {"package": "libz", "version": "3.0.0",
                                                  "day": 7, "requires": [req("zzz")]},
                            FEED, "fresh-2"), 201)
        # the quarter continues: lower days are stale
        self.err(self.s.call("POST", "/releases", {"package": "libz", "version": "3.1.0",
                                                   "day": 5}, FEED, "fresh-3"),
                 409, "stale_time")
        self.s.restart()
        self.assertEqual(self.s.get("/summary", OPS)[0], 200)
        self.assertEqual(self.s.call("POST", "/releases", {
            "ecosystem": "heron", "package": "hz", "version": "2.0", "day": 6}, FEED, "rel6")[0],
            201)

    def test_stage_2_document_floor_is_the_highest_recorded_day(self):
        old = self.two()
        populate(self, old)
        _, doc = old.call("GET", "/_test/export")
        self.assertEqual(self.s.call("POST", "/_test/import", doc)[0], 204)
        _, mine = self.s.call("GET", "/_test/export")
        self.assertEqual(mine["format"], "exposure-state/3")
        self.assertEqual(mine["state"]["as_of_floor"], doc["state"]["day"])

    def test_stage_2_document_still_validated(self):
        old = self.two()
        populate(self, old)
        _, doc = old.call("GET", "/_test/export")
        broken = json.loads(json.dumps(doc))
        broken["state"]["day"] += 1
        self.err(self.s.call("POST", "/_test/import", broken), 422, "validation_failed")
        wrong = json.loads(json.dumps(doc))
        wrong["state"]["releases"]["plain/libz"] = []
        self.err(self.s.call("POST", "/_test/import", wrong), 422, "validation_failed")
        self.assertEqual(self.ok(self.s.get("/exposures", OPS))["exposures"], [])

    def test_stage_1_document_chains_through(self):
        old = StageOne()
        self.addCleanup(old.stop)
        old.reset()
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            self.assertEqual(old.post("/releases", {"package": "libz", "version": v, "day": 0},
                                      FEED, f"r{v}")[0], 201)
        self.assertEqual(old.post("/advisories", A1, FEED)[0], 201)
        self.assertEqual(old.post("/deployments/d1/scans", {"day": 1, "packages": [
            {"package": "libz", "version": "1.0.0"}]}, SCANNER)[0], 200)
        _, doc = old.call("GET", "/_test/export")
        self.assertEqual(doc["format"], "exposure-state/1")
        self.assertEqual(self.s.call("POST", "/_test/import", doc)[0], 204)
        rows = self.ok(self.s.get("/exposures", OPS))["exposures"]
        self.assertEqual([(r["ecosystem"], r["package"], r["via"]) for r in rows],
                         [("plain", "libz", ["libz"])])
        self.assertEqual(self.s.call("POST", "/releases", {
            "package": "libz", "version": "1.0.0", "day": 0}, FEED, "r1.0.0"),
            (201, {"release": {"package": "libz", "version": "1.0.0", "day": 0}}))


if __name__ == "__main__":
    unittest.main()
