"""Stage-3 planner tests: the specification's example over HTTP, and seeded small worlds checked
against a brute-force rule-3/rule-4 verifier and the starting-policy oracle."""
import os
import random
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import policy_oracle as po  # noqa: E402
from test_service import FEED, OPS, SCANNER, Base  # noqa: E402

app = po.app


def req(package, introduced=None, fixed=None):
    return {"package": package, "range": {"introduced": introduced, "fixed": fixed}}


class SpecExample(Base):
    """Three packages at 1.0.0 on one deployment; both clients require libz below 1.1.0; an
    advisory covers libz below 1.1.0; api 2.0.0 and worker 2.0.0 are released (wren)."""

    FLEET = None

    def setUp(self):
        super().setUp()
        fleet = {"teams": [{"team_id": "t1", "token": "t1-tok"}],
                 "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3,
                                  "windows": [0, 1, 2, 3, 4, 5, 6]}],
                 "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}
        self.s.reset(fleet)

    def rel(self, pkg, ver, requires=()):
        self.ok(self.s.post("/releases", {"ecosystem": "wren", "package": pkg, "version": ver,
                                          "day": 0, "requires": list(requires)}, FEED), 201)

    def world(self, libz_two=True):
        self.rel("libz", "1.0.0")
        self.rel("libz", "1.1.0")
        if libz_two:
            self.rel("libz", "2.0.0")
        for p in ("api", "worker"):
            self.rel(p, "1.0.0", [req("libz", None, "1.1.0")])
        self.rel("api", "2.0.0", [req("libz", "1.1.0", None)])
        self.rel("worker", "2.0.0", [req("libz", "1.1.0", "2.0.0")])
        self.ok(self.s.post("/advisories", {
            "advisory_id": "A1", "ecosystem": "wren", "package": "libz", "severity": 80,
            "likelihood": 100, "ranges": [{"introduced": None, "fixed": "1.1.0"}], "day": 0},
            FEED), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"ecosystem": "wren", "package": p, "version": "1.0.0"}
            for p in ("libz", "api", "worker")]}, SCANNER))

    def plan(self, slots, day=1):
        return self.ok(self.s.post("/plans", {"day": day, "slots": slots}, OPS), 201)["plan"]

    def test_three_slots_close_it_together(self):
        self.world()
        plan = self.plan(3)
        self.assertEqual([(u["package"], u["version"]) for u in plan["upgrades"]],
                         [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")])
        self.assertEqual({u["deployment_id"] for u in plan["upgrades"]}, {"d1"})

    def test_more_slots_do_not_change_it(self):
        self.world()
        self.assertEqual(len(self.plan(50)["upgrades"]), 3)

    def test_two_slots_cannot_close_it(self):
        self.world()
        self.assertEqual(self.plan(2)["upgrades"], [])

    def test_one_and_no_slots(self):
        self.world()
        self.assertEqual(self.plan(1)["upgrades"], [])
        self.assertEqual(self.plan(0, day=2)["upgrades"], [])

    def test_libz_two_alone_is_not_allowed(self):
        # the worker requires libz below 2.0.0, so libz 2.0.0 is never in the plan
        self.world()
        for u in self.plan(10)["upgrades"]:
            self.assertFalse(u["package"] == "libz" and u["version"] == "2.0.0")

    def test_lone_closing_release_that_breaks_a_requirement_is_not_taken(self):
        self.world(libz_two=False)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 1, "packages": [
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "api", "version": "1.0.0"}]}, SCANNER))
        plan = self.plan(3, day=2)
        self.assertEqual([(u["package"], u["version"]) for u in plan["upgrades"]],
                         [("api", "2.0.0"), ("libz", "1.1.0")])

    def test_an_upgrade_may_repair_a_broken_requirement(self):
        # api 1.0.0 requires libz below 1.1.0 but libz 5.0.0 is run: broken, untouched pair
        self.rel("libz", "1.0.0")
        self.rel("libz", "5.0.0")
        self.rel("libz", "6.0.0")
        self.rel("api", "1.0.0", [req("libz", None, "1.1.0")])
        self.rel("api", "2.0.0", [req("libz", "6.0.0", None)])
        self.ok(self.s.post("/advisories", {
            "advisory_id": "A1", "ecosystem": "wren", "package": "libz", "severity": 80,
            "likelihood": 100, "ranges": [{"introduced": "5.0.0", "fixed": "6.0.0"}], "day": 0},
            FEED), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"ecosystem": "wren", "package": "libz", "version": "5.0.0"},
            {"ecosystem": "wren", "package": "api", "version": "1.0.0"}]}, SCANNER))
        plan = self.plan(2)
        self.assertEqual([(u["package"], u["version"]) for u in plan["upgrades"]],
                         [("api", "2.0.0"), ("libz", "6.0.0")])

    def test_a_requirement_on_a_package_not_run_blocks_the_upgrade(self):
        self.rel("libz", "1.0.0")
        self.rel("libz", "1.1.0")
        self.rel("libz", "1.2.0", [req("ghost")])
        self.ok(self.s.post("/advisories", {
            "advisory_id": "A1", "ecosystem": "wren", "package": "libz", "severity": 80,
            "likelihood": 100, "ranges": [{"introduced": None, "fixed": "1.1.0"}], "day": 0},
            FEED), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0"}]}, SCANNER))
        plan = self.plan(2)
        self.assertEqual([(u["package"], u["version"]) for u in plan["upgrades"]],
                         [("libz", "1.1.0")])

    def test_mutual_requirements_move_together_and_terminate(self):
        self.rel("a", "1.0.0", [req("b", None, "2.0.0")])
        self.rel("a", "2.0.0", [req("b", "2.0.0", None)])
        self.rel("b", "1.0.0", [req("a", None, "2.0.0")])
        self.rel("b", "2.0.0", [req("a", "2.0.0", None)])
        self.ok(self.s.post("/advisories", {
            "advisory_id": "A1", "ecosystem": "wren", "package": "a", "severity": 80,
            "likelihood": 100, "ranges": [{"introduced": None, "fixed": "2.0.0"}], "day": 0},
            FEED), 201)
        self.ok(self.s.post("/deployments/d1/scans", {"day": 0, "packages": [
            {"ecosystem": "wren", "package": "a", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "b", "version": "1.0.0"}]}, SCANNER))
        self.assertEqual(self.plan(1)["upgrades"], [])
        plan = self.plan(2, day=2)
        self.assertEqual([(u["package"], u["version"]) for u in plan["upgrades"]],
                         [("a", "2.0.0"), ("b", "2.0.0")])


class Random(unittest.TestCase):
    """Small worlds: every plan satisfies rule 3 and rule 4 (checked by brute force), and a
    quarter's loss is not worse than the starting policy's."""

    def world(self, seed, ecosystems):
        events, reset, names, ecos, ver = po.make_world(seed, ecosystems=ecosystems)
        st = app.State.from_reset(reset)
        rnd = random.Random(seed * 7919)
        po.initial_scan(st, random.Random(seed), names, ecos, ver)
        return st, events, rnd, (names, ecos, ver)

    def run_quarter(self, seed, ecosystems, who):
        st, events, rnd, bits = self.world(seed, ecosystems)
        slot_rnd = random.Random(seed + 1)
        loss = 0
        for day in range(len(events)):
            po.apply_events(st, rnd, day, events[day], *bits)
            slots = slot_rnd.choice([0, 1, 2, 3, 5, 8])
            if who == "oracle":
                plan = po.oracle_plan(st, day, slots)
            else:
                upgrades = app.make_plan(st, day, slots)
                plan = po.as_plan(st, upgrades)
                po.check_rule3(st, day, slots, plan)
                self.assertEqual(len(upgrades), len(plan))
                bad = po.rule4_violation(st, day, slots, plan)
                self.assertIsNone(bad, f"seed {seed} day {day} slots {slots}: {bad}")
            if who == "oracle":
                po.check_rule3(st, day, slots, plan)
                self.assertIsNone(po.rule4_violation(st, day, slots, plan),
                                  f"oracle seed {seed} day {day}")
            po.carry_out(st, day, plan)
            loss += po.risk_now(st, day)
        return loss

    def test_rules_hold_and_loss_is_not_worse_than_the_policy(self):
        worse = []
        for seed in range(12):
            eco = (("plain",), ("wren",), ("plain", "heron"), ("crane",))[seed % 4]
            ours = self.run_quarter(seed, eco, "ours")
            theirs = self.run_quarter(seed, eco, "oracle")
            if ours > theirs:
                worse.append((seed, ours, theirs))
        self.assertEqual(worse, [])


class Speed(unittest.TestCase):
    def test_dense_requirements_stay_inside_a_second(self):
        rnd = random.Random(5)
        deps = [{"deployment_id": f"d{i:03}", "team_id": "t", "criticality": 1 + i % 5,
                 "windows": [0, 1, 2, 3, 4, 5, 6]} for i in range(300)]
        st = app.State.from_reset({"teams": [{"team_id": "t", "token": "t"}],
                                   "deployments": deps, "feed_token": "f",
                                   "scanner_token": "s", "ops_token": "o"})
        pk = 60
        for p in range(pk):
            for v in range(30):
                requires = []
                for o in rnd.sample([x for x in range(pk) if x != p], 3):
                    lo = rnd.randint(0, 25)
                    requires.append({"package": f"p{o}", "range": {
                        "introduced": f"1.{lo}.0", "fixed": f"1.{lo + rnd.randint(1, 5)}.0"}})
                st.apply("release", {"ecosystem": "plain", "package": f"p{p}",
                                     "version": f"1.{v}.0", "day": 0, "requires": requires})
        for a in range(400):
            st.apply("advisory", {"advisory_id": f"A{a}", "ecosystem": "plain",
                                  "package": f"p{a % pk}", "ranges": [
                                      {"introduced": f"1.{a % 5}.0",
                                       "fixed": f"1.{5 + a % 20}.0"}],
                                  "severity": a % 101, "likelihood": a % 1001, "day": 0})
        for i, d in enumerate(deps):
            st.apply("scan", {"deployment_id": d["deployment_id"], "day": 1, "packages": [
                {"ecosystem": "plain", "package": f"p{(i + k) % pk}",
                 "version": f"1.{(i + k) % 10}.0"} for k in range(30)]})
        for slots in (1000, 40, 5):
            t = time.time()
            plan = app.make_plan(st, 2, slots)
            took = time.time() - t
            self.assertLess(took, 1.0, (slots, took))
            by = po.as_plan(st, plan)
            for dep_id, ups in po.by_dep(by).items():
                self.assertTrue(po.legal(st, dep_id, ups))
            self.assertLessEqual(po.slot_cost(by), slots)


if __name__ == "__main__":
    unittest.main()
