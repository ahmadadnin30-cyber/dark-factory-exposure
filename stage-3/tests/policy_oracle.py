"""Stage-3 test oracle, written from the specification text: rule 3 (with its requirement
sentence), rule 4 (by brute force over sets of upgrades of one deployment) and the starting
policy of "A starting policy". It works on `app.State` through its data only, never through
the planner, and is meant for small fleets."""
import itertools
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app  # noqa: E402


def newer_versions(st, key, running):
    """Orders of released, not yanked versions of `key` newer than `running`, oldest first."""
    gone = st.yanks.get(key, {})
    return sorted(t for t in st.releases.get(key, {}) if t not in gone and t > running)


def running(st, dep_id):
    dep = st.deployments[dep_id]
    return {k: app.vorder(k[0], t) for k, t in dep["packages"].items()}


def holds(st, run, final, owner, name, low, fixed):
    """One requirement of `owner` on `name` holds when `name` is run at a version inside."""
    b = (owner[0], name)
    if b not in run:
        return False
    v = final[b]
    return (low is None or v >= low) and (fixed is None or v < fixed)


def legal(st, dep_id, upgrades):
    """Rule 3 for one deployment's upgrades (a dict key -> order): after they are carried out
    together, every requirement of an upgraded package holds and so does every requirement on
    an upgraded package."""
    run = running(st, dep_id)
    final = dict(run)
    for key, t in upgrades.items():
        if key not in run or t <= run[key] or t not in st.releases.get(key, {}) \
                or t in st.yanks.get(key, {}):
            return False
        final[key] = t
    for a in run:
        for name, low, fixed in st.requirements(a, final[a]):
            b = (a[0], name)
            if (a in upgrades or b in upgrades) and not holds(st, run, final, a, name, low,
                                                               fixed):
                return False
    return True


def slot_cost(plan):
    """Slots a {(dep, key): order} plan takes."""
    groups = set()
    for (dep_id, key), t in plan.items():
        groups.add((dep_id, key, t) if key[0] == "plain" else (key, t))
    return len(groups)


def by_dep(plan):
    out = {}
    for (dep_id, key), t in plan.items():
        out.setdefault(dep_id, {})[key] = t
    return out


def eligible(st, day, dep_id):
    return day % 7 in st.deployments[dep_id]["windows"] and not st.frozen(dep_id, day)


def check_rule3(st, day, slots, plan):
    """Raise AssertionError unless `plan` ({(dep, key): order}) satisfies rule 3."""
    assert slot_cost(plan) <= slots, "more slots than allowed"
    for dep_id, ups in by_dep(plan).items():
        assert eligible(st, day, dep_id), f"{dep_id} is not in a window or is frozen"
        assert legal(st, dep_id, ups), f"{dep_id}: upgrades {ups} break rule 3"


def closed_by(st, dep_id, ups):
    """Open exposures of the deployment that upgrades `ups` close: [(advisory id)]."""
    out = []
    for advisory_id, e in st.exposures.get(dep_id, {}).items():
        t = ups.get(e["key"])
        if t is not None and not st.covers(st.advisories[advisory_id], t):
            out.append(advisory_id)
    return out


def all_sets(st, dep_id, base, limit_cost, taken_cost):
    """Every non-empty set of further upgrades of `dep_id` that rule 3 allows together with
    `base` (this deployment's upgrades already in the plan), costing at most `limit_cost` new
    slots; each as a dict key -> order. `taken_cost(key, t)` is the slots one upgrade takes."""
    run = running(st, dep_id)
    keys = sorted(k for k in run if k not in base)
    options = {k: newer_versions(st, k, run[k]) for k in keys}
    for size in range(1, len(keys) + 1):
        for chosen in itertools.combinations([k for k in keys if options[k]], size):
            for versions in itertools.product(*(options[k] for k in chosen)):
                s = dict(zip(chosen, versions))
                if sum(taken_cost(k, t) for k, t in s.items()) > limit_cost:
                    continue
                if legal(st, dep_id, {**base, **s}):
                    yield s


def plan_taken_cost(plan):
    groups = {(key, t) for (d, key), t in plan.items() if key[0] != "plain"}

    def cost(dep_id, key, t):
        return 0 if key[0] != "plain" and (key, t) in groups else 1
    return cost


def rule4_violation(st, day, slots, plan):
    """None, or a description of a set rule 3 would allow that closes an open exposure while
    the plan takes fewer than `slots` slots. `plan` is {(dep, key): order}."""
    used = slot_cost(plan)
    if used >= slots:
        return None
    cost = plan_taken_cost(plan)
    for dep_id in sorted(st.exposures):
        if not eligible(st, day, dep_id):
            continue
        base = by_dep(plan).get(dep_id, {})
        open_now = [a for a, e in st.exposures[dep_id].items() if e["key"] not in base]
        if not open_now:
            continue
        for s in all_sets(st, dep_id, base, slots - used, lambda k, t: cost(dep_id, k, t)):
            if any(a in open_now for a in closed_by(st, dep_id, s)):
                return dep_id, s
    return None


def weight(st, dep_id, advisory_id, e, day):
    a = st.advisories[advisory_id]
    return (st.deployments[dep_id]["criticality"] * a["severity"]
            * (10 if a["exploited_day"] is not None and a["exploited_day"] <= day else 1)
            * (5 if day > e["fix_by"] else 1))


def oracle_plan(st, day, slots):
    """The starting policy of the stage-3 specification. Returns {(dep, key): order}."""
    plan = {}

    def ranked():
        rows = []
        for dep_id in sorted(st.exposures):
            if not eligible(st, day, dep_id):
                continue
            run = running(st, dep_id)
            for advisory_id, e in st.exposures[dep_id].items():
                if any(not st.covers(st.advisories[advisory_id], t)
                       for t in newer_versions(st, e["key"], run[e["key"]])):
                    rows.append((-weight(st, dep_id, advisory_id, e, day), dep_id, advisory_id))
        return [(d, a) for _, d, a in sorted(rows)]

    while True:
        rows = ranked()
        added = False
        cost = plan_taken_cost(plan)
        for dep_id, advisory_id in rows:
            e = st.exposures[dep_id][advisory_id]
            key = e["key"]
            if (dep_id, key) in plan:
                continue
            run = running(st, dep_id)
            base = by_dep(plan).get(dep_id, {})
            for t in newer_versions(st, key, run[key]):
                if st.covers(st.advisories[advisory_id], t):
                    continue
                if not legal(st, dep_id, {**base, key: t}):
                    continue
                trial = {**plan, (dep_id, key): t}
                if slot_cost(trial) > slots:
                    continue
                plan = trial
                added = True
                break
            if added:
                break
        if added:
            continue
        for dep_id, advisory_id in rows:
            e = st.exposures[dep_id][advisory_id]
            key = e["key"]
            if (dep_id, key) in plan:
                continue
            base = by_dep(plan).get(dep_id, {})
            cost = plan_taken_cost(plan)
            options = [s for s in all_sets(st, dep_id, base, slots - slot_cost(plan),
                                           lambda k, t: cost(dep_id, k, t))
                       if key in s and not st.covers(st.advisories[advisory_id], s[key])]
            if options:
                s = min(options, key=lambda s: (len(s), sorted(s.items())))
                for k, t in s.items():
                    plan[(dep_id, k)] = t
                added = True
                break
        if not added:
            return plan


def as_plan(st, upgrades):
    """The service's upgrades list as {(dep, key): order}."""
    return {(u["deployment_id"], (u["ecosystem"], u["package"])):
            app.vorder(u["ecosystem"], u["version"]) for u in upgrades}


# ---- seeded worlds ---------------------------------------------------------------------

def make_world(seed, days=14, deployments=4, packages=4, versions=4, ecosystems=("plain",)):
    """A reproducible stream of events; returns (events by day, reset body)."""
    rnd = random.Random(seed)
    names = [f"p{i}" for i in range(packages)]
    teams = [{"team_id": "t", "token": "t"}]
    deps = [{"deployment_id": f"d{i}", "team_id": "t", "criticality": rnd.randint(1, 5),
             "windows": sorted(rnd.sample(range(7), rnd.randint(1, 4)))}
            for i in range(deployments)]
    reset = {"teams": teams, "deployments": deps, "feed_token": "f", "scanner_token": "s",
             "ops_token": "o"}
    events = {d: [] for d in range(days)}

    def ver(eco, i):
        return f"1.{i}.0" if eco in ("plain", "wren") else f"1.{i}"
    released = {}
    for eco in ecosystems:
        for n in names:
            released[(eco, n)] = [0]
            events[0].append(("release", {"ecosystem": eco, "package": n, "version": ver(eco, 0),
                                          "day": 0, "requires": []}))
    for d in range(days):
        for _ in range(rnd.randint(0, 3)):
            eco, n = rnd.choice(list(released))
            i = max(released[(eco, n)]) + 1 if rnd.random() < 0.7 else rnd.randint(0, versions)
            if i in released[(eco, n)] or i > versions + 3:
                continue
            requires = []
            for other in rnd.sample([x for x in names if x != n], rnd.randint(0, 2)):
                if (eco, other) not in released or rnd.random() < 0.3:
                    continue
                lo = rnd.choice([None, rnd.randint(0, 2)])
                hi = rnd.choice([None, (lo or 0) + rnd.randint(1, 3)])
                requires.append({"package": other, "range": {
                    "introduced": None if lo is None else ver(eco, lo),
                    "fixed": None if hi is None else ver(eco, hi)}})
            released[(eco, n)].append(i)
            events[d].append(("release", {"ecosystem": eco, "package": n,
                                          "version": ver(eco, i), "day": d,
                                          "requires": requires}))
        if rnd.random() < 0.5:
            eco, n = rnd.choice(list(released))
            hi = rnd.randint(1, versions)
            lo = rnd.choice([None, rnd.randint(0, hi - 1)])
            events[d].append(("advisory", {
                "advisory_id": f"A{d}", "ecosystem": eco, "package": n,
                "ranges": [{"introduced": None if lo is None else ver(eco, lo),
                            "fixed": ver(eco, hi)}],
                "severity": rnd.randint(0, 100), "likelihood": rnd.randint(0, 1000), "day": d}))
        if d > 2 and rnd.random() < 0.2:
            events[d].append(("exploited", {"advisory_id": f"A{rnd.randint(0, d - 1)}",
                                            "day": d}))
        if rnd.random() < 0.15:
            events[d].append(("yank_one", d))
        if rnd.random() < 0.15:
            events[d].append(("freeze_one", d))
    return events, reset, names, ecosystems, ver


def apply_events(st, rnd, day, events, names, ecosystems, ver):
    """Apply one day's feed events to `st` the way the service would. `rnd` is used only to
    pick yanks and freezes, so it must be separate per world and identically seeded."""
    for kind, payload in events:
        if kind == "release":
            key = (payload["ecosystem"], payload["package"])
            if app.vorder(key[0], payload["version"]) not in st.releases.get(key, {}):
                st.apply("release", payload)
        elif kind == "advisory":
            st.apply("advisory", payload)
        elif kind == "exploited":
            if payload["advisory_id"] in st.advisories \
                    and st.advisories[payload["advisory_id"]]["exploited_day"] is None:
                st.apply("exploited", payload)
        elif kind == "yank_one":
            pairs = [(k, t) for k, by in st.releases.items() for t in by
                     if t not in st.yanks.get(k, {})]
            if pairs:
                k, t = rnd.choice(sorted(pairs))
                st.apply("yank", {"ecosystem": k[0], "package": k[1],
                                  "version": st.releases[k][t][0], "day": day})
        elif kind == "freeze_one":
            dep_id = rnd.choice(sorted(st.deployments))
            st.apply("freeze", {"deployment_id": dep_id, "from": day + 1, "until": day + 2,
                                "day": day})


def initial_scan(st, rnd, names, ecosystems, ver, day=0):
    for dep_id in sorted(st.deployments):
        pk = []
        for eco in ecosystems:
            for n in names:
                if rnd.random() < 0.7:
                    pk.append({"ecosystem": eco, "package": n, "version": ver(eco, 0)})
        st.apply("scan", {"deployment_id": dep_id, "day": day, "packages": pk})


def carry_out(st, day, plan):
    """The teams carry out `plan` ({(dep, key): order}) and the scanner reports."""
    for dep_id, ups in by_dep(plan).items():
        packages = []
        for k, text in st.deployments[dep_id]["packages"].items():
            if k in ups:
                text = st.releases[k][ups[k]][0]
            packages.append({"ecosystem": k[0], "package": k[1], "version": text})
        st.apply("scan", {"deployment_id": dep_id, "day": day, "packages": packages})


def risk_now(st, day):
    return sum(weight(st, d, a, e, day) for d, held in st.exposures.items()
               for a, e in held.items())
