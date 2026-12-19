"""Exposure service, stage 3: requirements, top-level packages, reading the past (plus the
stage-2 ecosystems, shared slots, yanks, freezes and dashboard).

One process, standard library only. All state lives in memory behind one lock and is made
durable by an append-only journal: a mutation is applied in memory, queued on the journal
under the same lock (so journal order is apply order), and the response is sent only after the
journal has been fsynced past that record (group commit by a single flusher thread). Every
response, reads and refusals included, waits for the journal position it observed, so no
response ever describes state that a kill -9 could take back.
"""
from __future__ import annotations

import bisect
import hashlib
import heapq
import json
import math
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
FORMAT = "exposure-state/3"
FORMAT_V2 = "exposure-state/2"
FORMAT_V1 = "exposure-state/1"
MAX_REQUIRES = 10
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
LONGEST = 64

_N = r"(?:0|[1-9][0-9]{0,8})"
_PLAIN = re.compile(rf"({_N})\.({_N})\.({_N})")
_WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
                   r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
_HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
_CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_NUMBER = re.compile(_N)
_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}


# ---- versions ---------------------------------------------------------------------------

def _plain(text: str):
    found = _PLAIN.fullmatch(text)
    return tuple(int(p) for p in found.groups()) if found else None


def _wren(text: str):
    found = _WREN.fullmatch(text)
    if not found:
        return None
    core = tuple(int(n) for n in found.groups()[:3])
    if found[4] is None:
        return core, 1, ()
    ids = []
    for ident in found[4].split("."):
        if ident.isdigit():
            if not _NUMBER.fullmatch(ident):
                return None
            ids.append((1, int(ident)))
        else:
            ids.append((0, ident))
    return core, 0, tuple(ids)


def _heron(text: str):
    found = _HERON.fullmatch(text)
    if not found:
        return None
    epoch, release, pre, pre_n, other, other_n = found.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, n = (pre, pre_n) if pre else (other, other_n)
    return int(epoch or 0), tuple(numbers), _RANK[kind], int(n or 0)


def _crane_char(c: str) -> int:
    """`~` is older than the end of a run, which is older than letters, then `.`, then `+`."""
    return {"~": -1, ".": 300, "+": 301}.get(c, ord(c))


_CRANE_END = ((0,), 0)


def _crane_part(text: str) -> tuple:
    runs = [((*map(_crane_char, letters), 0), int(digits or 0))
            for letters, digits in re.findall(r"([^0-9]*)([0-9]*)", text) if letters or digits]
    return (*runs, _CRANE_END)


def _crane(text: str):
    found = _CRANE.fullmatch(text)
    if not found or re.search(r"[0-9]{10}", text):
        return None
    epoch, upstream, revision = found.groups()
    return int(epoch or 0), _crane_part(upstream), _crane_part(revision or "0")


_PARSERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}
_orders: dict = {}


def vorder(ecosystem: str, text):
    """What a version of `ecosystem` sorts by, or None when `text` is not such a version.
    Two versions are the same version exactly when their orders are equal."""
    if not isinstance(text, str) or len(text) > LONGEST or not text.isascii():
        return None
    key = (ecosystem, text)
    if key not in _orders:
        if len(_orders) > 200000:
            _orders.clear()
        _orders[key] = _PARSERS[ecosystem](text)
    return _orders[key]


# ---- errors and validation --------------------------------------------------------------

class Refusal(Exception):
    def __init__(self, status: int, code: str, message: str | None = None):
        super().__init__(code)
        self.status, self.code = status, code
        self.message = message or code.replace("_", " ")

    def payload(self) -> dict:
        return {"error": {"code": self.code, "message": self.message}}


def invalid(message: str = "validation failed") -> Refusal:
    return Refusal(422, "validation_failed", message)


def is_int(x) -> bool:
    return type(x) is int


def need_ecosystem(body: dict) -> str:
    if "ecosystem" not in body:
        return "plain"
    if not isinstance(body["ecosystem"], str) or body["ecosystem"] not in ECOSYSTEMS:
        raise invalid("unknown ecosystem")
    return body["ecosystem"]


def need_version(ecosystem: str, x):
    t = vorder(ecosystem, x)
    if t is None:
        raise invalid(f"not a {ecosystem} version")
    return t


def need_requires(ecosystem: str, own: str, x) -> list:
    """A release's requirements, as published: [{"package", "range": {"introduced", "fixed"}}]."""
    if not isinstance(x, list) or len(x) > MAX_REQUIRES:
        raise invalid(f"requires must be a list of at most {MAX_REQUIRES} requirements")
    out, seen = [], set()
    for item in x:
        item = need_object(item, ("package", "range"))
        name = need_package(item["package"])
        if name == own:
            raise invalid("a release cannot require its own package")
        if name in seen:
            raise invalid("a package is required twice")
        seen.add(name)
        r = need_object(item["range"], ("introduced", "fixed"))
        low = None if r["introduced"] is None else need_version(ecosystem, r["introduced"])
        high = None if r["fixed"] is None else need_version(ecosystem, r["fixed"])
        if low is not None and high is not None and not low < high:
            raise invalid("introduced must be older than fixed")
        out.append({"package": name,
                    "range": {"introduced": r["introduced"], "fixed": r["fixed"]}})
    return out


def parse_requires(ecosystem: str, requires: list) -> tuple:
    """(((ecosystem, package), introduced order or None, fixed order or None), ...) in listed
    order."""
    return tuple(((ecosystem, r["package"]),
                  None if r["range"]["introduced"] is None
                  else vorder(ecosystem, r["range"]["introduced"]),
                  None if r["range"]["fixed"] is None
                  else vorder(ecosystem, r["range"]["fixed"])) for r in requires)


def need_package(x) -> str:
    if not isinstance(x, str) or not PACKAGE_RE.fullmatch(x):
        raise invalid("not a package name")
    return x


def need_id(x) -> str:
    if not isinstance(x, str) or not ID_RE.fullmatch(x):
        raise invalid("not an id")
    return x


def need_day(x) -> int:
    if not is_int(x) or x < 0:
        raise invalid("day must be an integer of 0 or more")
    return x


def need_range(x, low: int, high: int, what: str) -> int:
    if not is_int(x) or not low <= x <= high:
        raise invalid(f"{what} must be an integer from {low} to {high}")
    return x


def need_windows(x) -> list:
    if not isinstance(x, list) or not x or len(set(x)) != len(x) \
            or not all(is_int(w) and 0 <= w <= 6 for w in x):
        raise invalid("windows must be a non-empty list of distinct integers 0..6")
    return list(x)


def need_object(body, required: tuple, optional: tuple = ()) -> dict:
    if not isinstance(body, dict):
        raise invalid("body must be an object")
    extra = set(body) - set(required) - set(optional)
    if extra:
        raise invalid(f"unexpected field {sorted(extra)[0]}")
    for name in required:
        if name not in body:
            raise invalid(f"missing field {name}")
    return body


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def band(severity: int) -> int:
    return 7 if severity >= 90 else 30 if severity >= 70 else 90 if severity >= 40 else 180


def parse_json(raw: bytes):
    def refuse(_):
        raise ValueError("constant")
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=refuse)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise invalid("body is not valid JSON") from None


def kname(key: tuple) -> str:
    return f"{key[0]}/{key[1]}"


def kparse(text: str) -> tuple:
    eco, _, package = text.partition("/")
    if eco not in ECOSYSTEMS or not PACKAGE_RE.fullmatch(package):
        raise ValueError("package key")
    return eco, package


# ---- the state --------------------------------------------------------------------------

class State:
    """Everything the service knows. `apply_*` are the only mutators; each is deterministic
    given its arguments, so the journal can replay them. A package is a key (ecosystem, name);
    a version is its order key, and the text as first written is kept beside it."""

    def __init__(self):
        self.config = None          # the reset body
        self.token_of: dict = {}    # token -> caller id
        self.current: dict = {}     # caller id -> its token
        self.held: set = set()      # every token ever held
        self.deployments: dict = {}
        self.releases: dict = {}    # key -> {order: [text, day]}
        self.yanks: dict = {}       # key -> {order: day}
        self.advisories: dict = {}
        self.by_package: dict = {}  # key -> [advisory ids]
        self.runs: dict = {}        # key -> {deployment id: order}
        self.exposures: dict = {}   # deployment id -> {advisory id: exposure}
        self.freezes: dict = {}     # deployment id -> [[from, until, day]]
        self.plans: dict = {}       # day -> plan
        self.day = 0
        self.idem: dict = {}        # caller id -> {key: [path, canon, status, response]}
        self.changes: list = []
        self.token_log: list = []
        self.dep_hist: dict = {}    # deployment id -> [[day, criticality, windows, last_scan_day, packages]]
        self.exp_hist: dict = {}    # deployment id -> [[advisory id, opened_day, fix_by, closed_day]]
        self.as_of_floor = 0        # the earliest day `as_of` may name
        self._order = None
        self._via: dict = {}        # packages tuple -> {package key: [top-level names]}
        self._requires: dict = {}   # (package key, version order) -> parsed requirements
        self._rev: dict = {}        # packages tuple -> {package key: [(requirer, low, fixed)]}
        self.epoch = 0              # moves whenever releases, yanks or advisories change
        self.plan_cache: dict = {}  # what planning can keep between plans, for one epoch
        self.plan_epoch = -1

    # -- setup ------------------------------------------------------------------------

    @staticmethod
    def from_reset(body: dict) -> "State":
        st = State()
        st.config = body
        for team in body["teams"]:
            st.set_token(f"team:{team['team_id']}", team["token"])
        for role in ("feed", "scanner", "ops"):
            st.set_token(role, body[f"{role}_token"])
        for d in body["deployments"]:
            st.deployments[d["deployment_id"]] = {
                "team_id": d["team_id"], "criticality": d["criticality"],
                "windows": list(d["windows"]), "packages": {}, "last_scan_day": None}
            st.dep_hist[d["deployment_id"]] = [[-1, d["criticality"], tuple(d["windows"]),
                                                None, ()]]
        return st

    def set_token(self, caller: str, token: str) -> None:
        old = self.current.get(caller)
        if old is not None:
            self.token_of.pop(old, None)
        self.current[caller] = token
        self.token_of[token] = caller
        self.held.add(token)

    # -- indexes ----------------------------------------------------------------------

    def order(self) -> list:
        if self._order is None:
            self._order = sorted((d, a) for d, held in self.exposures.items() for a in held)
        return self._order

    @staticmethod
    def covers(advisory: dict, t: tuple) -> bool:
        for low, fixed in advisory["_r"]:
            if (low is None or t >= low) and (fixed is None or t < fixed):
                return True
        return False

    def fix_by(self, advisory_id: str, opened: int) -> int:
        return opened + band(self.advisories[advisory_id]["severity"])

    def frozen(self, dep_id: str, day: int) -> bool:
        return any(a <= day <= b for a, b, _ in self.freezes.get(dep_id, ()))

    def released_text(self, key: tuple, order) -> str | None:
        found = self.releases.get(key, {}).get(order)
        return found[0] if found else None

    def planning_cache(self) -> dict:
        """A dict the planner keeps its per-package lists in; emptied whenever the releases,
        yanks or advisories change."""
        if self.plan_epoch != self.epoch:
            self.plan_cache, self.plan_epoch = {}, self.epoch
        return self.plan_cache

    def requirements(self, key: tuple, order) -> tuple:
        """Parsed requirements of one release (see `parse_requires`)."""
        found = self._requires.get((key, order))
        if found is None:
            release = self.releases.get(key, {}).get(order)
            found = parse_requires(key[0], release[2]) if release else ()
            self._requires[(key, order)] = found
        return found

    def via_map(self, packages: tuple) -> dict:
        """For a deployment running `packages` (a tuple of (ecosystem, name, version text)):
        {package key: names of the top-level packages that reach it}. An edge A -> B exists
        when A's running release lists B and the deployment runs B, whether or not the
        requirement holds."""
        found = self._via.get(packages)
        if found is not None:
            return found
        run = {(e, n): t for e, n, t in packages}
        edges = {}
        reached = set()
        for key, text in run.items():
            out = []
            for other, _, _ in self.requirements(key, vorder(key[0], text)):
                if other in run:
                    out.append(other)
                    reached.add(other)
            edges[key] = out
        found = {key: [] for key in run}
        for top in sorted(k for k in run if k not in reached):
            seen, stack = {top}, [top]
            while stack:
                for nxt in edges[stack.pop()]:
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            for key in seen:
                found[key].append(top[1])
        for names in found.values():
            names.sort()
        if len(self._via) > 50000:
            self._via.clear()
        self._via[packages] = found
        return found

    # -- mutators ---------------------------------------------------------------------

    def raise_day(self, day: int) -> None:
        if day > self.day:
            self.day = day

    def apply_release(self, a: dict) -> None:
        key = (a.get("ecosystem", "plain"), a["package"])
        order = vorder(key[0], a["version"])
        self.releases.setdefault(key, {})[order] = [a["version"], a["day"], a.get("requires", [])]
        self._requires[(key, order)] = parse_requires(key[0], a.get("requires", []))
        self.epoch += 1
        self.raise_day(a["day"])

    def apply_yank(self, a: dict) -> None:
        key = (a.get("ecosystem", "plain"), a["package"])
        self.yanks.setdefault(key, {})[vorder(key[0], a["version"])] = a["day"]
        self.epoch += 1
        self.raise_day(a["day"])

    def apply_freeze(self, a: dict) -> None:
        self.freezes.setdefault(a["deployment_id"], []).append(
            [a["from"], a["until"], a["day"]])
        self.raise_day(a["day"])

    def apply_advisory(self, a: dict) -> None:
        key = (a.get("ecosystem", "plain"), a["package"])
        adv = {"advisory_id": a["advisory_id"], "ecosystem": key[0], "package": a["package"],
               "ranges": a["ranges"], "severity": a["severity"],
               "likelihood": a["likelihood"], "published_day": a["day"],
               "exploited_day": None}
        self.attach(adv)
        self.advisories[adv["advisory_id"]] = adv
        self.by_package.setdefault(key, []).append(adv["advisory_id"])
        self.epoch += 1
        for dep_id, t in self.runs.get(key, {}).items():
            if self.covers(adv, t):
                self.open_exposure(dep_id, adv["advisory_id"], key,
                                   self.deployments[dep_id]["packages"][key], a["day"])
        self.raise_day(a["day"])

    @staticmethod
    def attach(adv: dict) -> None:
        eco = adv["ecosystem"]
        adv["_r"] = [(None if r["introduced"] is None else vorder(eco, r["introduced"]),
                      None if r["fixed"] is None else vorder(eco, r["fixed"]))
                     for r in adv["ranges"]]

    def open_exposure(self, dep_id, advisory_id, key, text, day) -> None:
        fix_by = self.fix_by(advisory_id, day)
        interval = [advisory_id, day, fix_by, None]
        self.exp_hist.setdefault(dep_id, []).append(interval)
        self.exposures.setdefault(dep_id, {})[advisory_id] = {
            "key": key, "version": text, "opened_day": day, "fix_by": fix_by,
            "iv": interval}
        self._order = None

    def apply_exploited(self, a: dict) -> None:
        self.advisories[a["advisory_id"]]["exploited_day"] = a["day"]
        self.raise_day(a["day"])

    def apply_scan(self, a: dict) -> None:
        dep_id, day = a["deployment_id"], a["day"]
        dep = self.deployments[dep_id]
        for key in dep["packages"]:
            self.runs.get(key, {}).pop(dep_id, None)
        packages = {}
        for p in a["packages"]:
            packages[(p.get("ecosystem", "plain"), p["package"])] = p["version"]
        dep["packages"] = packages
        dep["last_scan_day"] = day
        self.note(a["deployment_id"], day, dep, tuple(sorted((k[0], k[1], t)
                                                             for k, t in packages.items())))
        holding = {}
        for key, text in packages.items():
            t = vorder(key[0], text)
            self.runs.setdefault(key, {})[dep_id] = t
            for advisory_id in self.by_package.get(key, ()):
                if self.covers(self.advisories[advisory_id], t):
                    holding[advisory_id] = (key, text)
        held = self.exposures.setdefault(dep_id, {})
        for advisory_id in [x for x in held if x not in holding]:
            held.pop(advisory_id)["iv"][3] = day
            self._order = None
        for advisory_id, (key, text) in holding.items():
            if advisory_id in held:
                held[advisory_id]["version"] = text
            else:
                self.open_exposure(dep_id, advisory_id, key, text, day)
        if not held:
            self.exposures.pop(dep_id, None)
        self.raise_day(day)

    def apply_change(self, a: dict) -> None:
        dep = self.deployments[a["deployment_id"]]
        if "criticality" in a:
            dep["criticality"] = a["criticality"]
        if "windows" in a:
            dep["windows"] = list(a["windows"])
        self.changes.append(dict(a))
        self.note(a["deployment_id"], a["day"], dep, self.dep_hist[a["deployment_id"]][-1][4])
        self.raise_day(a["day"])

    def note(self, dep_id: str, day: int, dep: dict, packages: tuple) -> None:
        """Append what the deployment looked like at the end of `day` so far."""
        hist = self.dep_hist[dep_id]
        if hist[-1][4] == packages:
            packages = hist[-1][4]      # share the tuple
        hist.append([day, dep["criticality"], tuple(dep["windows"]), dep["last_scan_day"],
                     packages])

    def apply_token(self, a: dict) -> None:
        self.set_token(a["caller"], a["token"])
        self.token_log.append({"caller": a["caller"], "day": a["day"]})
        self.raise_day(a["day"])

    def apply_plan(self, a: dict) -> None:
        self.plans[a["day"]] = {"day": a["day"], "slots": a["slots"], "upgrades": a["upgrades"]}
        self.raise_day(a["day"])

    def apply(self, name: str, args: dict) -> None:
        getattr(self, "apply_" + name)(args)

    # -- views ------------------------------------------------------------------------

    def deployment_view(self, dep_id: str) -> dict:
        d = self.deployments[dep_id]
        return {"deployment_id": dep_id, "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": [{"ecosystem": k[0], "package": k[1], "version": d["packages"][k]}
                             for k in sorted(d["packages"])],
                "last_scan_day": d["last_scan_day"]}

    def advisory_view(self, advisory_id: str) -> dict:
        a = self.advisories[advisory_id]
        return {k: a[k] for k in ("advisory_id", "ecosystem", "package", "ranges", "severity",
                                  "likelihood", "published_day", "exploited_day")}

    def exposure_view(self, dep_id: str, advisory_id: str) -> dict:
        e = self.exposures[dep_id][advisory_id]
        a = self.advisories[advisory_id]
        via = self.via_map(self.dep_hist[dep_id][-1][4]).get(e["key"], [])
        return {"deployment_id": dep_id, "advisory_id": advisory_id, "ecosystem": e["key"][0],
                "package": e["key"][1], "version": e["version"], "via": list(via),
                "opened_day": e["opened_day"],
                "fix_by": e["fix_by"], "exploited": a["exploited_day"] is not None,
                "overdue": self.day > e["fix_by"]}

    # -- the past -----------------------------------------------------------------------

    def snapshot(self, dep_id: str, day: int) -> list:
        """What the deployment looked like at the end of `day`: the last history entry made on
        a day up to it, [day, criticality, windows, last_scan_day, packages]."""
        entries = self.dep_hist[dep_id]
        found = bisect.bisect_right(entries, day, key=lambda e: e[0]) - 1
        return entries[max(found, 0)]

    def deployment_view_at(self, dep_id: str, day: int) -> dict:
        snap = self.snapshot(dep_id, day)
        return {"deployment_id": dep_id, "team_id": self.deployments[dep_id]["team_id"],
                "criticality": snap[1], "windows": list(snap[2]),
                "packages": [{"ecosystem": e, "package": n, "version": t}
                             for e, n, t in snap[4]],
                "last_scan_day": snap[3]}

    def exposures_at(self, dep_id: str, day: int, ecosystem=None) -> list:
        """[(advisory id, exposure view)] open on the deployment at the end of `day`, in
        advisory order."""
        intervals = self.exp_hist.get(dep_id)
        if not intervals:
            return []
        snap = self.snapshot(dep_id, day)
        texts = {(e, n): t for e, n, t in snap[4]}
        via = self.via_map(snap[4])
        out = []
        for advisory_id, opened, fix_by, closed in intervals:
            if opened > day or (closed is not None and closed <= day):
                continue
            a = self.advisories[advisory_id]
            if ecosystem is not None and a["ecosystem"] != ecosystem:
                continue
            key = (a["ecosystem"], a["package"])
            out.append((advisory_id, {
                "deployment_id": dep_id, "advisory_id": advisory_id,
                "ecosystem": key[0], "package": key[1], "version": texts[key],
                "via": list(via.get(key, ())), "opened_day": opened, "fix_by": fix_by,
                "exploited": a["exploited_day"] is not None and a["exploited_day"] <= day,
                "overdue": day > fix_by}))
        out.sort(key=lambda row: row[0])
        return out

    def summary_at(self, day: int) -> dict:
        opened = overdue = exploited = risk = 0
        for dep_id, intervals in self.exp_hist.items():
            crit = None
            for advisory_id, since, fix_by, closed in intervals:
                if since > day or (closed is not None and closed <= day):
                    continue
                if crit is None:
                    crit = self.snapshot(dep_id, day)[1]
                a = self.advisories[advisory_id]
                late = day > fix_by
                hot = a["exploited_day"] is not None and a["exploited_day"] <= day
                opened += 1
                overdue += late
                exploited += hot
                risk += crit * a["severity"] * (10 if hot else 1) * (5 if late else 1)
        return {"day": day, "open_exposures": opened, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    def weight(self, dep_id: str, advisory_id: str, e: dict, day: int) -> int:
        a = self.advisories[advisory_id]
        exploited = a["exploited_day"] is not None and a["exploited_day"] <= day
        return (self.deployments[dep_id]["criticality"] * a["severity"]
                * (10 if exploited else 1) * (5 if day > e["fix_by"] else 1))

    def summary(self) -> dict:
        opened = overdue = exploited = risk = 0
        for dep_id, held in self.exposures.items():
            for advisory_id, e in held.items():
                opened += 1
                overdue += self.day > e["fix_by"]
                exploited += self.advisories[advisory_id]["exploited_day"] is not None
                risk += self.weight(dep_id, advisory_id, e, self.day)
        return {"day": self.day, "open_exposures": opened, "overdue": overdue,
                "exploited_open": exploited, "risk": risk}

    # -- export / import --------------------------------------------------------------

    def dump(self) -> dict:
        return {
            "config": self.config,
            "tokens": {"current": self.current, "held": sorted(self.held)},
            "deployments": {
                dep_id: {**{k: v for k, v in d.items() if k != "packages"},
                         "packages": [[k[0], k[1], d["packages"][k]] for k in sorted(d["packages"])]}
                for dep_id, d in self.deployments.items()},
            "releases": {kname(k): [v for v in by.values()]
                         for k, by in self.releases.items()},
            "yanks": {kname(k): [[self.released_text(k, o), day] for o, day in by.items()]
                      for k, by in self.yanks.items()},
            "freezes": self.freezes,
            "advisories": {k: {f: v for f, v in a.items() if f != "_r"}
                           for k, a in self.advisories.items()},
            "exposures": [{"deployment_id": d, "advisory_id": a,
                           "ecosystem": self.exposures[d][a]["key"][0],
                           "package": self.exposures[d][a]["key"][1],
                           **{k: v for k, v in self.exposures[d][a].items()
                              if k not in ("key", "iv")}}
                          for d, a in self.order()],
            "plans": {str(k): v for k, v in self.plans.items()},
            "day": self.day,
            "idem": self.idem,
            "changes": self.changes,
            "token_log": self.token_log,
            "as_of_floor": self.as_of_floor,
            "dep_hist": {dep_id: self.dump_history(entries)
                         for dep_id, entries in self.dep_hist.items()},
            "exp_hist": self.exp_hist,
        }

    @staticmethod
    def dump_history(entries: list) -> list:
        """[[day, criticality, windows, last_scan_day, packages]]: the first entry lists its
        packages as [ecosystem, package, version]; a later one lists what changed since the
        entry before ([.., null] for a package no longer run) or is null when nothing did."""
        out = []
        before: dict = {}
        previous = None
        for day, crit, windows, last, packages in entries:
            if previous is None:
                delta = [list(p) for p in packages]
                before = {(e, n): t for e, n, t in packages}
            elif packages is previous:
                delta = None
            else:
                now = {(e, n): t for e, n, t in packages}
                delta = [[e, n, t] for (e, n), t in now.items() if before.get((e, n)) != t] \
                    + [[e, n, None] for (e, n) in before if (e, n) not in now] or None
                before = now
            previous = packages
            out.append([day, crit, list(windows), last, delta])
        return out

    @staticmethod
    def load_history(entries: list) -> list:
        out = []
        now: dict = {}
        current: tuple = ()
        for i, (day, crit, windows, last, delta) in enumerate(entries):
            if i == 0:
                if not isinstance(delta, list):
                    raise ValueError("history")
                now = {(e, n): t for e, n, t in delta}
                current = tuple(sorted((e, n, t) for (e, n), t in now.items()))
            elif delta is not None:
                for e, n, t in delta:
                    if t is None:
                        now.pop((e, n))
                    else:
                        now[(e, n)] = t
                current = tuple(sorted((e, n, t) for (e, n), t in now.items()))
            out.append([day, crit, tuple(windows), last, current])
        return out

    @staticmethod
    def from_v1(doc: dict) -> dict:
        """The stage-1 export's state as a stage-2 one: every package is in plain."""
        doc = json.loads(json.dumps(doc))
        doc["releases"] = {f"plain/{p}": [[v, d] for v, d in by.items()]
                           for p, by in doc["releases"].items()}
        doc["yanks"], doc["freezes"] = {}, {}
        for dep in doc["deployments"].values():
            dep["packages"] = [["plain", p, v] for p, v in sorted(dep["packages"].items())]
        for a in doc["advisories"].values():
            a["ecosystem"] = "plain"
        for e in doc["exposures"]:
            e["ecosystem"] = "plain"
        return doc

    @staticmethod
    def from_v2(doc: dict) -> dict:
        """A stage-2 export's state as a stage-3 one: nothing requires anything, and the past
        starts at the highest day the document records."""
        doc = json.loads(json.dumps(doc))
        doc["releases"] = {name: [[text, day, []] for text, day in entries]
                           for name, entries in doc["releases"].items()}
        days = [doc["day"]]
        days += [d for entries in doc["releases"].values() for _, d, _ in entries]
        days += [d for entries in doc["yanks"].values() for _, d in entries]
        days += [f[2] for fs in doc["freezes"].values() for f in fs]
        days += [a["published_day"] for a in doc["advisories"].values()]
        days += [a["exploited_day"] for a in doc["advisories"].values()
                 if a["exploited_day"] is not None]
        days += [d["last_scan_day"] for d in doc["deployments"].values()
                 if d["last_scan_day"] is not None]
        days += [c["day"] for c in doc["changes"]] + [t["day"] for t in doc["token_log"]]
        days += [int(k) for k in doc["plans"]] + [e["opened_day"] for e in doc["exposures"]]
        floor = max(d for d in days if is_int(d))
        doc["as_of_floor"] = floor
        doc["dep_hist"] = {dep_id: [[floor, d["criticality"], list(d["windows"]),
                                     d["last_scan_day"], [list(p) for p in d["packages"]]]]
                           for dep_id, d in doc["deployments"].items()}
        doc["exp_hist"] = {}
        for e in doc["exposures"]:
            doc["exp_hist"].setdefault(e["deployment_id"], []).append(
                [e["advisory_id"], e["opened_day"], e["fix_by"], None])
        return doc

    @staticmethod
    def load(doc: dict) -> "State":
        """Rebuild a state from `dump()`. Raises on anything that does not fit."""
        st = State()
        cfg = doc["config"]
        if cfg is not None:
            check_reset(cfg)
        st.config = cfg
        tokens = doc["tokens"]
        st.current = dict(tokens["current"])
        st.held = set(tokens["held"])
        st.token_of = {t: c for c, t in st.current.items()}
        if len(st.token_of) != len(st.current) or not set(st.current.values()) <= st.held:
            raise ValueError("tokens")
        for dep_id, d in doc["deployments"].items():
            packages = {}
            for eco, package, text in d["packages"]:
                key = (eco, package)
                if eco not in ECOSYSTEMS or vorder(eco, text) is None or key in packages \
                        or not PACKAGE_RE.fullmatch(package):
                    raise ValueError("package")
                packages[key] = text
            st.deployments[dep_id] = {**{k: v for k, v in d.items() if k != "packages"},
                                      "packages": packages}
        for name, entries in doc["releases"].items():
            key = kparse(name)
            by = st.releases.setdefault(key, {})
            for text, day, requires in entries:
                order = vorder(key[0], text)
                if order is None or order in by or not is_int(day):
                    raise ValueError("release")
                by[order] = [text, day, need_requires(key[0], key[1], requires)]
        for name, entries in doc["yanks"].items():
            key = kparse(name)
            for text, day in entries:
                order = vorder(key[0], text)
                if order not in st.releases.get(key, {}):
                    raise ValueError("yank")
                st.yanks.setdefault(key, {})[order] = day
        st.freezes = {dep: [list(f) for f in fs] for dep, fs in doc["freezes"].items()}
        for advisory_id, a in doc["advisories"].items():
            adv = dict(a)
            if adv["ecosystem"] not in ECOSYSTEMS:
                raise ValueError("ecosystem")
            st.attach(adv)
            st.advisories[advisory_id] = adv
            st.by_package.setdefault((adv["ecosystem"], adv["package"]), []).append(advisory_id)
        for dep_id, d in st.deployments.items():
            for key, text in d["packages"].items():
                st.runs.setdefault(key, {})[dep_id] = vorder(key[0], text)
        for dep_id, entries in doc["dep_hist"].items():
            st.dep_hist[dep_id] = st.load_history(entries)
        for dep_id, intervals in doc["exp_hist"].items():
            st.exp_hist[dep_id] = [list(iv) for iv in intervals]
        open_now: dict = {}
        for dep_id, intervals in st.exp_hist.items():
            for iv in intervals:
                if iv[3] is None:
                    if (dep_id, iv[0]) in open_now:
                        raise ValueError("exposure history")
                    open_now[(dep_id, iv[0])] = iv
        if len(open_now) != len(doc["exposures"]):
            raise ValueError("exposure history")
        for e in doc["exposures"]:
            interval = open_now.get((e["deployment_id"], e["advisory_id"]))
            if interval is None:
                raise ValueError("exposure history")
            st.exposures.setdefault(e["deployment_id"], {})[e["advisory_id"]] = {
                "key": (e["ecosystem"], e["package"]), "iv": interval,
                **{k: e[k] for k in ("version", "opened_day", "fix_by")}}
        st.as_of_floor = doc["as_of_floor"]
        st.plans = {int(k): v for k, v in doc["plans"].items()}
        st.day = doc["day"]
        st.idem = doc["idem"]
        st.changes = doc["changes"]
        st.token_log = doc["token_log"]
        st.check()
        return st

    def check(self) -> None:
        """Referential integrity of a loaded state."""
        if not is_int(self.day) or self.day < 0:
            raise ValueError("day")
        if not is_int(self.as_of_floor) or not 0 <= self.as_of_floor <= self.day:
            raise ValueError("as_of floor")
        if set(self.dep_hist) != set(self.deployments) or not set(self.exp_hist) <= set(self.deployments):
            raise ValueError("history")
        for dep_id, dep in self.deployments.items():
            entries = self.dep_hist[dep_id]
            if not entries or any(not is_int(e[0]) or e[0] < -1 or e[0] > self.day
                                  for e in entries) \
                    or any(a[0] > b[0] for a, b in zip(entries, entries[1:])):
                raise ValueError("history days")
            _, crit, windows, last, packages = entries[-1]
            if crit != dep["criticality"] or list(windows) != list(dep["windows"]) \
                    or last != dep["last_scan_day"] \
                    or {(e, n): t for e, n, t in packages} != dep["packages"] \
                    or len(packages) != len(dep["packages"]):
                raise ValueError("history does not end at the current record")
            for e in entries:
                if not is_int(e[1]) or not 1 <= e[1] <= 5 or len(e[2]) == 0:
                    raise ValueError("history entry")
                for eco, name, text in e[4]:
                    if eco not in ECOSYSTEMS or vorder(eco, text) is None \
                            or not PACKAGE_RE.fullmatch(name):
                        raise ValueError("history package")
        for dep_id, intervals in self.exp_hist.items():
            for advisory_id, opened, fix_by, closed in intervals:
                if advisory_id not in self.advisories or not is_int(opened) \
                        or not is_int(fix_by) or (closed is not None and (
                            not is_int(closed) or closed < opened or closed > self.day)):
                    raise ValueError("exposure history entry")
        for dep_id, dep in self.deployments.items():
            if dep["team_id"] is None or f"team:{dep['team_id']}" not in self.current:
                raise ValueError("team")
            for key, text in dep["packages"].items():
                if vorder(key[0], text) not in self.releases.get(key, {}):
                    raise ValueError("release")
        for dep_id in self.freezes:
            if dep_id not in self.deployments:
                raise ValueError("freeze")
        for dep_id, held in self.exposures.items():
            if dep_id not in self.deployments:
                raise ValueError("deployment")
            for advisory_id, e in held.items():
                adv = self.advisories[advisory_id]
                key = (adv["ecosystem"], adv["package"])
                text = self.deployments[dep_id]["packages"].get(key)
                t = vorder(key[0], text) if text is not None else None
                if t is None or not self.covers(adv, t) or e["key"] != key \
                        or e["version"] != text or e["iv"][1] != e["opened_day"] \
                        or e["iv"][2] != e["fix_by"] \
                        or e["fix_by"] != self.fix_by(advisory_id, e["opened_day"]):
                    raise ValueError("exposure")
        for dep_id, dep in self.deployments.items():
            for key, text in dep["packages"].items():
                t = vorder(key[0], text)
                for advisory_id in self.by_package.get(key, ()):
                    if self.covers(self.advisories[advisory_id], t) \
                            and advisory_id not in self.exposures.get(dep_id, {}):
                        raise ValueError("missing exposure")


def check_reset(body) -> None:
    """Validate a reset body (spec §4); raises Refusal 422."""
    body = need_object(body, ("teams", "deployments", "feed_token", "scanner_token",
                              "ops_token"))
    tokens = []
    for name in ("feed_token", "scanner_token", "ops_token"):
        if not isinstance(body[name], str) or not body[name]:
            raise invalid(f"{name} must be a non-empty string")
        tokens.append(body[name])
    if not isinstance(body["teams"], list) or not isinstance(body["deployments"], list):
        raise invalid("teams and deployments must be lists")
    teams = set()
    for t in body["teams"]:
        t = need_object(t, ("team_id", "token"))
        for k in ("team_id", "token"):
            if not isinstance(t[k], str) or not t[k]:
                raise invalid(f"{k} must be a non-empty string")
        if t["team_id"] in teams:
            raise invalid("duplicate team_id")
        teams.add(t["team_id"])
        tokens.append(t["token"])
    if len(set(tokens)) != len(tokens):
        raise invalid("tokens must be unique")
    seen = set()
    for d in body["deployments"]:
        d = need_object(d, ("deployment_id", "team_id", "criticality", "windows"))
        if not isinstance(d["deployment_id"], str) or not d["deployment_id"]:
            raise invalid("deployment_id must be a non-empty string")
        if d["deployment_id"] in seen:
            raise invalid("duplicate deployment_id")
        seen.add(d["deployment_id"])
        if not isinstance(d["team_id"], str) or d["team_id"] not in teams:
            raise invalid("deployment team_id is not a listed team")
        need_range(d["criticality"], 1, 5, "criticality")
        need_windows(d["windows"])


# ---- the journal ------------------------------------------------------------------------

class Journal:
    """Append-only file of JSON lines with group commit. `append` is called under the state
    lock and returns a sequence number; `wait(seq)` returns once that record is fsynced."""

    def __init__(self, directory: str):
        os.makedirs(directory, exist_ok=True)
        self.dir = directory
        self.path = os.path.join(directory, "journal.jsonl")
        self.cond = threading.Condition()
        self.io = threading.Lock()
        self.buf: list = []
        self.seq = self.durable = 0
        self.fd = -1

    def replay(self):
        """Yield every complete record; drop a torn tail; open the file for appending."""
        good = 0
        if os.path.exists(self.path):
            with open(self.path, "rb") as f:
                data = f.read()
            pos = 0
            while pos < len(data):
                end = data.find(b"\n", pos)
                if end < 0:
                    break
                try:
                    record = json.loads(data[pos:end])
                except ValueError:
                    break
                yield record
                pos = good = end + 1
            if good != len(data):
                with open(self.path, "r+b") as f:
                    f.truncate(good)
                    f.flush()
                    os.fsync(f.fileno())
        self.fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        os.fsync(self.fd)
        self.sync_dir()

    def sync_dir(self) -> None:
        fd = os.open(self.dir, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def start(self) -> None:
        threading.Thread(target=self.flusher, daemon=True).start()

    def append(self, record: dict) -> int:
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        with self.cond:
            self.seq += 1
            self.buf.append(line)
            self.cond.notify_all()
            return self.seq

    def wait(self, seq: int) -> None:
        with self.cond:
            while self.durable < seq:
                self.cond.wait()

    def flusher(self) -> None:
        while True:
            with self.cond:
                while not self.buf:
                    self.cond.wait()
            with self.io:
                with self.cond:
                    batch, upto, self.buf = self.buf, self.seq, []
                if not batch:
                    continue
                try:
                    data = b"".join(batch)
                    view = memoryview(data)
                    while view:
                        view = view[os.write(self.fd, view):]
                    os.fsync(self.fd)
                except OSError as exc:
                    sys.stderr.write(f"journal write failed: {exc}\n")
                    os._exit(70)
            with self.cond:
                self.durable = max(self.durable, upto)
                self.cond.notify_all()

    def replace(self, record: dict) -> None:
        """Atomically make the journal just `record`; pending records are superseded."""
        line = (json.dumps(record, separators=(",", ":")) + "\n").encode()
        with self.io:
            with self.cond:
                self.buf = []
                upto = self.seq
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "wb") as f:
                    f.write(line)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.path)
                self.sync_dir()
                new = os.open(self.path, os.O_WRONLY | os.O_APPEND, 0o644)
            except OSError as exc:
                sys.stderr.write(f"journal replace failed: {exc}\n")
                os._exit(70)
            old, self.fd = self.fd, new
            if old >= 0:
                os.close(old)
            with self.cond:
                self.durable = max(self.durable, upto)
                self.cond.notify_all()


# ---- the planner ------------------------------------------------------------------------

SEARCH_NODES = 1000         # nodes of the joint search of one deployment, per search
PLAN_NODES = 6000          # nodes of all the joint searches of one plan (a fixed work bound,
                            # so a plan never depends on the speed of the machine)
OPTIONS_PER_END = 2         # legal closing versions kept per end of a pair's candidates
MAX_EXTRA = 6               # upgrades a joint set may hold besides the one that closes


def legal_set(st: State, run: dict, rev: dict, upgrades: dict) -> bool:
    """Rule 3's requirement sentence for one deployment: after `upgrades` ({package key: new
    version order}) are carried out together, every requirement of an upgraded package holds
    and so does every requirement on an upgraded package. `run` is {package key: order} of
    what the deployment runs and `rev` {package key: [(requiring key, low, fixed)]} the
    requirements its running releases make. Pairs with no upgraded side are not looked at."""
    for a, ta in upgrades.items():
        for b, low, fixed in st.requirements(a, ta):
            tb = upgrades.get(b)
            if tb is None:
                tb = run.get(b)
                if tb is None:
                    return False
            if (low is not None and tb < low) or (fixed is not None and tb >= fixed):
                return False
    for b, tb in upgrades.items():
        for a, low, fixed in rev.get(b, ()):
            if a not in upgrades and ((low is not None and tb < low)
                                      or (fixed is not None and tb >= fixed)):
                return False
    return True


def reverse_requirements(st: State, run: dict) -> dict:
    rev: dict = {}
    for a, ta in run.items():
        for b, low, fixed in st.requirements(a, ta):
            rev.setdefault(b, []).append((a, low, fixed))
    return rev


class Planner:
    """One plan. The unit of choice is a bundle: the upgrades of one wren, heron or crane
    package to one version (one slot however many deployments), or a single plain upgrade
    (one slot). A pair's worth is the loss it avoids until its deployment's next free window.
    Bundles of single upgrades are taken greedily by worth (first those that gain, then any
    that closes an exposure); then sets of upgrades of one deployment that are only allowed
    together are searched for, so that no slot stays free while some set could still close an
    open exposure (rule 4). Every step checks `legal_set` on the deployment's whole union."""

    def __init__(self, st: State, day: int, slots: int):
        self.st, self.day, self.slots = st, day, slots
        self.nodes = 0                  # joint search nodes used by this plan
        self.left = slots
        self.taken: set = set()         # (eco, package, version order) bundles taken
        self.U: dict = {}               # deployment id -> {package key: version order}
        self.texts: dict = {}           # (package key, order) -> text
        self.stamp: dict = {}           # deployment id -> number of upgrades added so far
        self.order: list = []           # (deployment id, key) in insertion order
        self.hazard: dict = {}
        self.segments: dict = {}
        kept = st.planning_cache()
        self.cover_cache = kept.setdefault("cover", {})
        self.cand_cache = kept.setdefault("candidates", {})
        self.exposed_cache: dict = {}
        self.fit_cache: dict = {}
        self.prefix_cache: dict = {}
        self.opened_cache: dict = {}
        # keys any release requires, or has requirements of: legality can depend on them
        self.involved = kept.get("involved")
        if self.involved is None:
            self.involved = kept["involved"] = set()
            for key, by in st.releases.items():
                for rel in by.values():
                    if rel[2]:
                        self.involved.add(key)
                        for r in rel[2]:
                            self.involved.add((key[0], r["package"]))

    # -- parts ------------------------------------------------------------------------

    def factor(self, advisory_id: str, j: int) -> float:
        """Expected multiplier for exploitation on day+j."""
        a = self.st.advisories[advisory_id]
        if a["exploited_day"] is not None:
            return 10.0
        key = (advisory_id, j)
        if key not in self.hazard:
            like = a["likelihood"] / 1000
            alive = math.exp(-max(0, self.day - a["published_day"]) / 10)
            denom = 1 - like + like * alive
            residual = like * alive / denom if denom > 0 else 0.0
            self.hazard[key] = 1 + 9 * residual * (1 - math.exp(-(j + 1) / 10))
        return self.hazard[key]

    def prefix(self, advisory_id: str) -> list:
        """prefix[g] = the sum of `factor` over the first g days from today."""
        found = self.prefix_cache.get(advisory_id)
        if found is None:
            found = [0.0]
            for j in range(14):
                found.append(found[-1] + self.factor(advisory_id, j))
            self.prefix_cache[advisory_id] = found
        return found

    def cover(self, key: tuple, t) -> frozenset:
        """The advisories whose ranges contain version order `t` of package `key`."""
        found = self.cover_cache.get((key, t))
        if found is None:
            st = self.st
            found = frozenset(a for a in st.by_package.get(key, ())
                              if st.covers(st.advisories[a], t))
            self.cover_cache[(key, t)] = found
        return found

    def candidate_lists(self, key: tuple, whole: bool) -> tuple:
        """([(order, text, covering ids)], [order]): released, not yanked versions, oldest
        first. Unless `whole`, only the newest version of each run of versions with the same
        advisories (the others cannot differ for a package no requirement mentions)."""
        found = self.cand_cache.get((key, whole))
        if found is None:
            st = self.st
            gone = st.yanks.get(key, {})
            out: list = []
            for t in sorted(o for o in st.releases.get(key, ()) if o not in gone):
                entry = (t, st.releases[key][t][0], self.cover(key, t))
                if not whole and out and out[-1][2] == entry[2]:
                    out[-1] = entry
                else:
                    out.append(entry)
            found = self.cand_cache[(key, whole)] = (out, [e[0] for e in out])
        return found

    def candidates(self, key: tuple, running, whole: bool) -> list:
        """The candidates of `key` newer than `running` (everything when it is None)."""
        out, orders = self.candidate_lists(key, whole)
        return out if running is None else out[bisect.bisect_right(orders, running):]

    def closing(self, key: tuple, exposed, running, wanted=None) -> list:
        """The candidates of `key` newer than `running` that close one of the advisories in
        `exposed`. With `wanted` ([(requiring key, introduced, fixed)] of what the deployment
        runs), only those inside every range that running packages require of `key`."""
        out, orders = self.candidate_lists(key, key in self.involved)
        start, stop = bisect.bisect_right(orders, running), len(out)
        for _, low, fixed in wanted or ():
            if low is not None:
                start = max(start, bisect.bisect_left(orders, low))
            if fixed is not None:
                stop = min(stop, bisect.bisect_left(orders, fixed))
        return [e for e in out[start:stop] if any(a not in e[2] for a in exposed)]

    def some_legal(self, dep_id: str, key: tuple, closing: list) -> list:
        """At most OPTIONS_PER_END candidates of `closing` from each end that the deployment's
        own requirements allow (before the plan has any upgrade there): the oldest and the
        newest ones are the ones a plan wants, and one legal candidate is enough for rule 4."""
        run, cached, requirements = self.run[dep_id], self.st._requires, self.st.requirements
        low, high, i, j = [], [], 0, len(closing) - 1
        for side in (0, 1):
            found = low if side == 0 else high
            while i <= j and len(found) < OPTIONS_PER_END:
                at = i if side == 0 else j
                t = closing[at][0]
                if side == 0:
                    i += 1
                else:
                    j -= 1
                needs = cached.get((key, t))
                if needs is None:
                    needs = requirements(key, t)
                for b, lo, fixed in needs:
                    tb = run.get(b)
                    if tb is None or (lo is not None and tb < lo) \
                            or (fixed is not None and tb >= fixed):
                        break
                else:
                    found.append(closing[at])
        return low + high[::-1]

    def window_open(self, dep_id: str) -> bool:
        dep = self.st.deployments[dep_id]
        return self.day % 7 in dep["windows"] and not self.st.frozen(dep_id, self.day)

    def gap(self, dep_id: str) -> int:
        dep, st = self.st.deployments[dep_id], self.st
        return next((k for k in range(1, 15)
                     if (self.day + k) % 7 in dep["windows"]
                     and not st.frozen(dep_id, self.day + k)), 14)

    def exposed(self, dep_id: str, key: tuple) -> dict:
        """{advisory id: (exposure, loss until the deployment's next free window)} for the
        open exposures of the deployment on `key`."""
        grouped = self.exposed_cache.get(dep_id)
        if grouped is None:
            st, gap = self.st, self.gap_of[dep_id]
            crit = st.deployments[dep_id]["criticality"]
            grouped = {}
            for advisory_id, e in st.exposures.get(dep_id, {}).items():
                pre = self.prefix(advisory_id)
                late = min(gap, max(0, e["fix_by"] - self.day + 1))   # first day that is overdue
                loss = crit * st.advisories[advisory_id]["severity"] \
                    * (pre[gap] + 4 * (pre[gap] - pre[late]))
                grouped.setdefault(e["key"], {})[advisory_id] = (e, loss)
            self.exposed_cache[dep_id] = grouped
        return grouped.get(key, {})

    def opened(self, dep_id: str, advisory_id: str) -> float:
        """The loss until the deployment's next free window of an exposure to the advisory
        that is not open yet."""
        found = self.opened_cache.get((dep_id, advisory_id))
        if found is None:
            st = self.st
            found = st.deployments[dep_id]["criticality"] \
                * st.advisories[advisory_id]["severity"] \
                * self.prefix(advisory_id)[self.gap_of[dep_id]]
            self.opened_cache[(dep_id, advisory_id)] = found
        return found

    def net(self, dep_id: str, key: tuple, t, cover: frozenset) -> float:
        """What moving `key` on `dep_id` to version order `t` is worth until the deployment's
        next free window: the loss it avoids less the loss of the exposures it opens."""
        exposed = self.exposed(dep_id, key)
        total = 0.0
        for advisory_id, (_, loss) in exposed.items():
            if advisory_id not in cover:
                total += loss
        for advisory_id in cover:
            if advisory_id not in exposed:
                total -= self.opened(dep_id, advisory_id)
        return total

    def closes(self, dep_id: str, key: tuple, cover: frozenset) -> bool:
        return any(a not in cover for a in self.exposed(dep_id, key))

    def cost(self, key: tuple, t) -> int:
        """Slots adding this upgrade to the plan takes."""
        if key[0] == "plain":
            return 1
        return 0 if (key[0], key[1], t) in self.taken else 1

    def fits(self, dep_id: str, key: tuple, t) -> bool:
        """Rule 3's requirement sentence for the deployment's union with this upgrade."""
        if key not in self.involved:
            return True
        stamp = self.stamp.get(dep_id, 0)
        if not stamp:       # nothing else in the plan for this deployment yet
            run = self.run[dep_id]
            for b, low, fixed in self.st.requirements(key, t):
                tb = run.get(b)
                if tb is None or (low is not None and tb < low) \
                        or (fixed is not None and tb >= fixed):
                    return False
            for a, low, fixed in self.reverse(dep_id).get(key, ()):
                if (low is not None and t < low) or (fixed is not None and t >= fixed):
                    return False
            return True
        seen = self.fit_cache.get((dep_id, key, t))
        if seen is not None and seen[0] == stamp:
            return seen[1]
        union = dict(self.U.get(dep_id, ()))
        union[key] = t
        ok = legal_set(self.st, self.run[dep_id], self.reverse(dep_id), union)
        self.fit_cache[(dep_id, key, t)] = (stamp, ok)
        return ok

    def add(self, dep_id: str, key: tuple, t, text: str) -> None:
        if key[0] == "plain":
            self.left -= 1
        elif (key[0], key[1], t) not in self.taken:
            self.taken.add((key[0], key[1], t))
            self.left -= 1
        self.U.setdefault(dep_id, {})[key] = t
        self.texts[(key, t)] = text
        self.order.append((dep_id, key))
        self.stamp[dep_id] = self.stamp.get(dep_id, 0) + 1

    # -- the plan ---------------------------------------------------------------------

    def prepare(self, dep_id: str) -> None:
        """What the deployment runs now and how long until its next free window."""
        st = self.st
        self.run[dep_id] = {k: st.runs[k][dep_id] for k in st.deployments[dep_id]["packages"]}
        self.gap_of[dep_id] = self.gap(dep_id)

    def reverse(self, dep_id: str) -> dict:
        """{package key: [(requiring key, introduced, fixed)]} the deployment's running
        releases require of each package."""
        found = self.rev.get(dep_id)
        if found is None:
            st = self.st
            packages = st.dep_hist[dep_id][-1][4]
            found = st._rev.get(packages)
            if found is None:
                if len(st._rev) > 20000:
                    st._rev.clear()
                found = st._rev[packages] = reverse_requirements(st, self.run[dep_id])
            self.rev[dep_id] = found
        return found

    def run_plan(self) -> list:
        st = self.st
        if self.slots <= 0:
            return []
        self.run: dict = {}
        self.rev: dict = {}
        self.gap_of: dict = {}
        groups: dict = {}   # group id -> [pair]; a pair is [deployment id, key, options, done, bound]
        for dep_id in sorted(st.exposures):
            if not self.window_open(dep_id):
                continue
            self.prepare(dep_id)
            for key in sorted({e["key"] for e in st.exposures[dep_id].values()}):
                bound = sum(loss for _, loss in self.exposed(dep_id, key).values())
                gid = (key[0], key[1], dep_id if key[0] == "plain" else "")
                groups.setdefault(gid, []).append([dep_id, key, None, False, bound])
        self.greedy(groups)
        self.joint()
        return self.finish()

    def options(self, pair: list) -> dict:
        """{version order: (text, worth, closes)} of the pair's single upgrades that close an
        exposure and that rule 3 allows on their own: the oldest and the newest few."""
        dep_id, key = pair[0], pair[1]
        exposed = self.exposed(dep_id, key)
        closing = self.closing(key, exposed, self.run[dep_id][key], self.reverse(dep_id).get(key))
        legal_ones = [e for e in closing if self.fits(dep_id, key, e[0])] \
            if len(closing) <= 2 * OPTIONS_PER_END else self.some_legal(dep_id, key, closing)
        return {t: (text, self.net(dep_id, key, t, cover), True)
                for t, text, cover in legal_ones}

    def best(self, groups: dict, gid: tuple, phase: int):
        """The best bundle of a group: (worth, version order, text, member pairs)."""
        tally: dict = {}
        for pair in groups[gid]:
            if pair[3]:
                continue
            dep_id, key = pair[0], pair[1]
            if pair[2] is None:
                pair[2] = self.options(pair)
            for t, (text, net, closes) in pair[2].items():
                if not closes or (phase == 1 and net <= 0) or not self.fits(dep_id, key, t):
                    continue
                entry = tally.setdefault(t, [0.0, text, []])
                entry[0] += net
                entry[2].append(pair)
        if not tally:
            return None
        t = max(tally, key=lambda o: (tally[o][0], o))
        return tally[t][0], t, tally[t][1], tally[t][2]

    def greedy(self, groups: dict) -> None:
        """Take bundles by worth. A group is first keyed by the most it could be worth (what
        its exposures would cost until the next window) and looked at only when it comes up;
        a plan that fills its slots never looks at most of the groups."""
        for phase in (1, 2):
            heap = [(-sum(p[4] for p in pairs if not p[3]), gid)
                    for gid, pairs in groups.items()]
            heapq.heapify(heap)
            while self.left > 0 and heap:
                _, gid = heapq.heappop(heap)
                found = self.best(groups, gid, phase)
                if not found:
                    continue
                if heap and -found[0] > heap[0][0]:
                    heapq.heappush(heap, (-found[0], gid))      # something may be worth more
                    continue
                _, t, text, members = found
                for pair in members:
                    pair[3] = True
                    self.add(pair[0], pair[1], t, text)
                again = self.best(groups, gid, phase)
                if again:
                    heapq.heappush(heap, (-again[0], gid))
            if self.left <= 0:
                break

    # -- sets of upgrades that are only allowed together --------------------------------

    def joint(self) -> None:
        """Rule 4: while a slot is free, take a set of upgrades of one deployment that rule 3
        allows together with what the plan already has there and that closes an open exposure.
        A deployment's search result stays good until the plan gains an upgrade of its own."""
        if self.left <= 0:
            return
        st = self.st
        found: dict = {}        # deployment id -> (stamp, [(worth, set)])
        # the deployments with the most to lose first, so a plan's work bound is spent there
        deps = sorted(self.run, key=lambda d: (-sum(
            loss for by in self.exposed_cache[d].values() for _, loss in by.values()), d))
        for phase in (1, 2):
            while self.left > 0:
                best = None
                for dep_id in deps:
                    cached = found.get(dep_id)
                    if cached is None or cached[0] != self.stamp.get(dep_id, 0):
                        cached = (self.stamp.get(dep_id, 0), self.search(dep_id))
                        found[dep_id] = cached
                    for members, worth in cached[1]:
                        extra = sum(self.cost(k, t) for k, t, _ in members)
                        if extra > self.left or (phase == 1 and worth <= 0):
                            continue
                        rank = (-(worth / extra if extra else 1e18 + worth), len(members),
                                dep_id, [(k, t) for k, t, _ in members])
                        if best is None or rank < best[0]:
                            best = (rank, dep_id, members)
                if best is None:
                    break
                for key, t, text in best[2]:
                    self.add(best[1], key, t, text)

    def search(self, dep_id: str) -> list:
        """[(members, worth)] for sets of upgrades of `dep_id` that closes an open exposure
        and is legal together with the plan's upgrades there; those with the fewest upgrades
        found within the node budget and the free slots. A member is (key, order, text)."""
        st = self.st
        run, rev, u0 = self.run[dep_id], self.reverse(dep_id), self.U.get(dep_id, {})
        versions: dict = {}

        def newer(key):
            if key not in versions:
                versions[key] = self.candidates(key, run[key], True)
            return versions[key]

        if self.nodes >= PLAN_NODES:
            return []
        keys = [k for k in sorted({e["key"] for e in st.exposures[dep_id].values()})
                if k not in u0]
        closers: dict = {}

        def seeds_of(key):
            """The versions of `key` that close one of the deployment's exposures on it."""
            if key not in closers:
                closers[key] = [(key, e[0]) for e in self.closing(
                    key, self.exposed(dep_id, key), run[key])]
            return closers[key]
        nodes = [0]
        results: list = []

        def violation(union: dict):
            """The first requirement of `union` that fails: (unassigned package, wanted
            check) or False when it cannot be mended."""
            for a in sorted(union):
                for b, low, fixed in st.requirements(a, union[a]):
                    tb = union.get(b, run.get(b))
                    if tb is None or (low is not None and tb < low) \
                            or (fixed is not None and tb >= fixed):
                        if b in union or b not in run:
                            return False
                        return ("b", b, low, fixed)
            for b in sorted(union):
                tb = union[b]
                for a, low, fixed in rev.get(b, ()):
                    if a not in union and ((low is not None and tb < low)
                                           or (fixed is not None and tb >= fixed)):
                        return ("a", a, b, tb)
            return None

        def extend(assign: dict, spent: int, room: int, cost: int) -> None:
            if nodes[0] >= SEARCH_NODES or self.nodes >= PLAN_NODES:
                return
            nodes[0] += 1
            self.nodes += 1
            union = {**u0, **assign}
            bad = violation(union)
            if bad is None:
                results.append(dict(assign))
                return
            if bad is False or room <= spent:
                return
            if bad[0] == "b":
                _, b, low, fixed = bad
                options = [(t, text) for t, text, _ in newer(b)
                           if (low is None or t >= low) and (fixed is None or t < fixed)]
                who = b
            else:
                _, a, b, tb = bad
                options = []
                for t, text, _ in newer(a):
                    ok = True
                    for other, low, fixed in st.requirements(a, t):
                        if other == b and ((low is not None and tb < low)
                                                  or (fixed is not None and tb >= fixed)):
                            ok = False
                    if ok:
                        options.append((t, text))
                who = a
            for t, text in options:
                if nodes[0] >= SEARCH_NODES or self.nodes >= PLAN_NODES:
                    return
                price = self.cost(who, t)
                if cost + price > self.left:
                    continue
                assign[who] = t
                extend(assign, spent + 1, room, cost + price)
                del assign[who]

        for room in range(MAX_EXTRA + 1):
            for key in keys:
                for seed in seeds_of(key):
                    if nodes[0] >= SEARCH_NODES or self.nodes >= PLAN_NODES:
                        break
                    price = self.cost(*seed)
                    if price > self.left:
                        continue
                    extend({seed[0]: seed[1]}, 0, room, price)
            if results:
                break
            if nodes[0] >= SEARCH_NODES or self.nodes >= PLAN_NODES:
                break
        out, seen = [], set()
        for assign in results:
            ident = frozenset(assign.items())
            if ident in seen:
                continue
            seen.add(ident)
            members = []
            worth = 0.0
            for key, t in sorted(assign.items()):
                text = st.releases[key][t][0]
                members.append((key, t, text))
                worth += self.net(dep_id, key, t, self.cover(key, t))
            out.append((members, worth))
        return out

    # -- the end ----------------------------------------------------------------------

    def finish(self) -> list:
        """Re-validate the plan; drop the newest upgrades of anything that fails (a plan
        must never break rule 3)."""
        while True:
            bad = self.broken()
            if bad is None:
                break
            for i in range(len(self.order) - 1, -1, -1):
                if bad == "slots" or self.order[i][0] == bad:
                    dep_id, key = self.order.pop(i)
                    del self.U[dep_id][key]
                    break
        upgrades = [{"deployment_id": d, "ecosystem": k[0], "package": k[1],
                     "version": self.texts[(k, self.U[d][k])]} for d, k in self.order]
        upgrades.sort(key=lambda u: (u["deployment_id"], u["ecosystem"], u["package"]))
        return upgrades

    def broken(self):
        """None when the plan satisfies rule 3, else "slots" or the offending deployment."""
        st = self.st
        groups = set()
        for dep_id, ups in self.U.items():
            if not ups:
                continue
            if not self.window_open(dep_id):
                return dep_id
            for key, t in ups.items():
                run = self.run[dep_id].get(key)
                if run is None or t <= run or t not in st.releases.get(key, {}) \
                        or t in st.yanks.get(key, {}):
                    return dep_id
                groups.add((dep_id,) + key if key[0] == "plain" else (key[0], key[1], t))
            if not legal_set(st, self.run[dep_id], self.reverse(dep_id), ups):
                return dep_id
        return "slots" if len(groups) > self.slots else None


def make_plan(st: State, day: int, slots: int) -> list:
    return Planner(st, day, slots).run_plan()


# ---- the dashboard ----------------------------------------------------------------------

DASHBOARD = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Exposure dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body { font: 14px/1.4 system-ui, sans-serif; margin: 1.5rem; color: #1b1f23; }
h1 { font-size: 1.3rem; margin: 0 0 1rem; }
.bar { display: flex; gap: .5rem; align-items: center; flex-wrap: wrap; margin-bottom: .75rem; }
input, select, button { font: inherit; padding: .3rem .5rem; }
.error { color: #b00020; margin: .5rem 0; }
dl.summary { display: grid; grid-template-columns: repeat(5, auto); gap: .25rem 1.5rem;
  margin: .75rem 0; }
dl.summary dt { color: #57606a; font-size: .85em; }
dl.summary dd { margin: 0; font-size: 1.2rem; font-variant-numeric: tabular-nums; }
.row { display: grid; grid-template-columns: 14rem 12rem 8rem 6rem 6rem; gap: .5rem;
  padding: .2rem 0; border-bottom: 1px solid #e5e7eb; }
.head { font-weight: 600; color: #57606a; }
.state-exploited { color: #b00020; font-weight: 600; }
.state-overdue { color: #9a6700; font-weight: 600; }
</style>
</head>
<body>
<h1>Exposure</h1>
<div class="bar">
<label>Ops token <input data-testid="dashboard-token" type="text" autocomplete="off"
  spellcheck="false"></label>
<button data-testid="dashboard-open" type="button">Open</button>
<button data-testid="dashboard-refresh" type="button">Refresh</button>
<label>Ecosystem <select data-testid="exposures-ecosystem">
<option value="">every ecosystem</option>
<option value="plain">plain</option>
<option value="wren">wren</option>
<option value="heron">heron</option>
<option value="crane">crane</option>
</select></label>
</div>
<p class="error" role="alert" data-testid="dashboard-error" hidden></p>
<section id="fleet" hidden>
<dl class="summary">
<div><dt>Day</dt><dd data-testid="summary-day"></dd></div>
<div><dt>Open exposures</dt><dd data-testid="summary-open-exposures"></dd></div>
<div><dt>Overdue</dt><dd data-testid="summary-overdue"></dd></div>
<div><dt>Exploited</dt><dd data-testid="summary-exploited-open"></dd></div>
<div><dt>Risk</dt><dd data-testid="summary-risk"></dd></div>
</dl>
<div class="row head"><span>Exposure</span><span>Package</span><span>Version</span>
<span>Fix by</span><span>State</span></div>
<div data-testid="exposures"></div>
</section>
<script>
(function () {
  "use strict";
  var q = function (id) { return document.querySelector('[data-testid="' + id + '"]'); };
  var latest = 0;

  function fail(message) {
    q("dashboard-error").textContent = message;
    q("dashboard-error").hidden = false;
    document.getElementById("fleet").hidden = true;
    q("exposures").textContent = "";
    ["day", "open-exposures", "overdue", "exploited-open", "risk"].forEach(function (name) {
      q("summary-" + name).textContent = "";
    });
  }

  function cell(testid, text, cls) {
    var el = document.createElement("span");
    el.setAttribute("data-testid", testid);
    el.textContent = text;
    if (cls) { el.className = cls; }
    return el;
  }

  function show(summary, listed) {
    q("dashboard-error").hidden = true;
    q("dashboard-error").textContent = "";
    var fields = { "day": "day", "open-exposures": "open_exposures", "overdue": "overdue",
                   "exploited-open": "exploited_open", "risk": "risk" };
    Object.keys(fields).forEach(function (name) {
      q("summary-" + name).textContent = String(summary[fields[name]]);
    });
    var box = q("exposures");
    box.textContent = "";
    listed.exposures.slice(0, 50).forEach(function (e) {
      var id = "exposure-" + e.deployment_id + "/" + e.advisory_id;
      var state = e.exploited ? "exploited" : (e.overdue ? "overdue" : "open");
      var row = document.createElement("div");
      row.className = "row";
      row.setAttribute("data-testid", id);
      var name = document.createElement("span");
      name.textContent = e.deployment_id + " / " + e.advisory_id;
      row.appendChild(name);
      row.appendChild(cell(id + "-package", e.ecosystem + " " + e.package));
      row.appendChild(cell(id + "-version", String(e.version)));
      row.appendChild(cell(id + "-due", String(e.fix_by)));
      row.appendChild(cell(id + "-state", state, "state-" + state));
      box.appendChild(row);
    });
    document.getElementById("fleet").hidden = false;
  }

  function get(path, token) {
    return fetch(path, { headers: { "Authorization": "Bearer " + token },
                         cache: "no-store" });
  }

  function load() {
    var mine = ++latest;
    var token = q("dashboard-token").value;
    var eco = q("exposures-ecosystem").value;
    var path = "/exposures?limit=50" + (eco ? "&ecosystem=" + encodeURIComponent(eco) : "");
    return Promise.all([get("/summary", token), get(path, token)]).then(function (answers) {
      if (mine !== latest) { return null; }
      if (answers[0].status !== 200 || answers[1].status !== 200) {
        var denied = answers[0].status === 401 || answers[0].status === 403;
        fail(denied ? "That is not the ops token." : "The fleet could not be read.");
        return null;
      }
      return Promise.all([answers[0].json(), answers[1].json()]).then(function (bodies) {
        if (mine === latest) { show(bodies[0], bodies[1]); }
      });
    }).catch(function () {
      if (mine === latest) { fail("The fleet could not be read."); }
    });
  }

  var opened = false;
  q("dashboard-open").addEventListener("click", function () { opened = true; load(); });
  q("dashboard-refresh").addEventListener("click", function () { load(); });
  q("exposures-ecosystem").addEventListener("change", function () { if (opened) { load(); } });
})();
</script>
</body>
</html>
"""


class Raw:
    """A response that is not JSON."""

    def __init__(self, content_type: str, body: bytes):
        self.content_type, self.body = content_type, body


# ---- the application --------------------------------------------------------------------

IDEM_KEY_MAX = 200


class App:
    def __init__(self, directory: str):
        self.lock = threading.Lock()
        self.journal = Journal(directory)
        self.st = State()
        for record in self.journal.replay():
            self.replay(record)
        self.journal.start()

    # -- journal records ---------------------------------------------------------------

    def replay(self, record: dict) -> None:
        try:
            op = record.get("op")
            if op and op[0] == "reset":
                self.st = State.from_reset(op[1])
            elif op and op[0] == "import":
                self.st = State.load(op[1])
            else:
                if op:
                    self.st.apply(op[0], op[1])
                if record.get("idem"):
                    self.remember(*record["idem"])
        except Exception as exc:  # a record we cannot apply must not stop the service
            sys.stderr.write(f"journal record skipped: {exc!r}\n")

    def remember(self, caller, key, path, canon, status, response) -> None:
        self.st.idem.setdefault(caller, {})[key] = [path, canon, status, response]

    def commit(self, op, idem) -> None:
        """Journal a mutation, then apply it. Called under the lock."""
        self.journal.append({"op": op, "idem": idem})
        if op:
            self.st.apply(op[0], op[1])
        if idem:
            self.remember(*idem)

    # -- entry point -------------------------------------------------------------------

    def handle(self, method: str, target: str, headers, raw: bytes):
        """Returns (status, payload-or-None, journal sequence to wait for)."""
        parts = urlsplit(target)
        with self.lock:
            try:
                status, payload = self.dispatch(method, parts.path, parts.query, headers, raw)
            except Refusal as r:
                status, payload = r.status, r.payload()
            return status, payload, self.journal.seq

    def dispatch(self, method, path, query, headers, raw):
        if path == "/health":
            if method != "GET":
                raise Refusal(405, "method_not_allowed")
            return 200, {"status": "ok"}
        if path == "/dashboard":
            if method != "GET":
                raise Refusal(405, "method_not_allowed")
            return 200, Raw("text/html; charset=utf-8", DASHBOARD.encode())
        if path == "/_test/reset":
            return self.reset(raw) if method == "POST" else self.not_allowed()
        if path == "/_test/export":
            return self.export() if method == "GET" else self.not_allowed()
        if path == "/_test/import":
            return self.import_(raw) if method == "POST" else self.not_allowed()
        route, params = None, None
        allowed_methods = set()
        for m, pattern, name, roles in ROUTES:
            found = pattern.fullmatch(path)
            if found:
                allowed_methods.add(m)
                if m == method:
                    route, params = (name, roles), [unquote(g) for g in found.groups()]
        if route is None:
            if allowed_methods:
                raise Refusal(405, "method_not_allowed")
            raise Refusal(404, "not_found", "no such route")
        name, roles = route
        caller = self.authenticate(headers)
        kind = "team" if caller.startswith("team:") else caller
        if kind not in roles:
            raise Refusal(403, "forbidden", "this caller may not do that")
        return getattr(self, "do_" + name)(caller, params, query, headers, raw)

    @staticmethod
    def not_allowed():
        raise Refusal(405, "method_not_allowed")

    def authenticate(self, headers) -> str:
        value = headers.get("Authorization")
        if value:
            pieces = value.split(None, 1)
            if len(pieces) == 2 and pieces[0].lower() == "bearer":
                caller = self.st.token_of.get(pieces[1].strip())
                if caller:
                    return caller
        raise Refusal(401, "unauthenticated", "missing or unknown token")

    # -- test endpoints ----------------------------------------------------------------

    def reset(self, raw):
        body = parse_json(raw)
        check_reset(body)
        st = State.from_reset(body)
        self.journal.replace({"op": ["reset", body], "idem": None})
        self.st = st
        return 204, None

    def export(self):
        state = self.st.dump()
        return 200, {"format": FORMAT, "sha256": digest(state), "state": state}

    def import_(self, raw):
        doc = parse_json(raw)
        try:
            if not isinstance(doc, dict) or set(doc) != {"format", "sha256", "state"} \
                    or doc["format"] not in (FORMAT, FORMAT_V2, FORMAT_V1) \
                    or doc["sha256"] != digest(doc["state"]):
                raise ValueError("not an export")
            state = doc["state"]
            if doc["format"] == FORMAT_V1:
                state = State.from_v1(state)
            if doc["format"] != FORMAT:
                state = State.from_v2(state)
            st = State.load(state)
        except Exception:
            raise invalid("not a document this service exported") from None
        self.journal.replace({"op": ["import", st.dump()], "idem": None})
        self.st = st
        return 204, None

    # -- reads -------------------------------------------------------------------------

    def visible_deployment(self, caller: str, dep_id: str) -> dict:
        dep = self.st.deployments.get(dep_id)
        if dep is None or (caller.startswith("team:") and caller != f"team:{dep['team_id']}"):
            raise Refusal(404, "not_found", "no such deployment")
        return dep

    def as_of(self, pairs):
        """The `as_of` query parameter: None, or a day from the earliest the service can
        answer for up to the highest accepted day (`422` otherwise)."""
        values = [v for k, v in pairs if k == "as_of"]
        if not values:
            return None
        text = values[0]
        if len(values) > 1 or not (text.isascii() and text.isdigit()) or len(text) > 18 \
                or not self.st.as_of_floor <= int(text) <= self.st.day:
            raise invalid("as_of must be a day from the earliest answerable up to the "
                          "highest accepted day")
        return int(text)

    def do_deployment_get(self, caller, params, query, headers, raw):
        self.visible_deployment(caller, params[0])
        day = self.as_of(parse_qsl(query, keep_blank_values=True))
        if day is None:
            return 200, {"deployment": self.st.deployment_view(params[0])}
        return 200, {"deployment": self.st.deployment_view_at(params[0], day)}

    def do_advisory_get(self, caller, params, query, headers, raw):
        if params[0] not in self.st.advisories:
            raise Refusal(404, "not_found", "no such advisory")
        return 200, {"advisory": self.st.advisory_view(params[0])}

    def do_summary(self, caller, params, query, headers, raw):
        day = self.as_of(parse_qsl(query, keep_blank_values=True))
        return 200, self.st.summary() if day is None else self.st.summary_at(day)

    def do_exposures(self, caller, params, query, headers, raw):
        pairs = parse_qsl(query, keep_blank_values=True)
        args = dict(pairs)
        only = args.get("deployment_id")
        if only is not None:
            self.visible_deployment(caller, only)
        limit = 100
        if "limit" in args:
            text = args["limit"]
            if not (text.isascii() and text.isdigit()) or len(text) > 18 \
                    or not 1 <= int(text) <= 500:
                raise invalid("limit must be an integer from 1 to 500")
            limit = int(text)
        after = None
        if "after" in args:
            pair = args["after"].split("/")
            if len(pair) != 2 or not all(ID_RE.fullmatch(p) for p in pair):
                raise invalid("after must be <deployment_id>/<advisory_id>")
            after = tuple(pair)
        ecosystem = args.get("ecosystem")
        if ecosystem is not None and ecosystem not in ECOSYSTEMS:
            raise invalid("unknown ecosystem")
        day = self.as_of(pairs)
        st = self.st
        team = caller[5:] if caller.startswith("team:") else None
        if day is not None:
            return 200, self.exposures_at(day, only, team, ecosystem, after, limit)
        order = st.order()
        start = bisect.bisect_right(order, after) if after else 0
        if only is not None:
            start = max(start, bisect.bisect_left(order, (only, "")))
        rows, more = [], False
        for i in range(start, len(order)):
            dep_id, advisory_id = order[i]
            if only is not None and dep_id != only:
                if dep_id > only:
                    break
                continue
            if team is not None and st.deployments[dep_id]["team_id"] != team:
                continue
            if ecosystem is not None and st.exposures[dep_id][advisory_id]["key"][0] != ecosystem:
                continue
            if len(rows) == limit:
                more = True
                break
            rows.append(st.exposure_view(dep_id, advisory_id))
        return 200, {"exposures": rows, "has_more": more}

    def exposures_at(self, day, only, team, ecosystem, after, limit) -> dict:
        """GET /exposures as the fleet stood at the end of `day`."""
        st = self.st
        rows, more = [], False
        for dep_id in sorted(st.exp_hist):
            if only is not None and dep_id != only:
                continue
            if after is not None and dep_id < after[0]:
                continue
            if team is not None and st.deployments[dep_id]["team_id"] != team:
                continue
            for advisory_id, row in st.exposures_at(dep_id, day, ecosystem):
                if after is not None and (dep_id, advisory_id) <= after:
                    continue
                if len(rows) == limit:
                    more = True
                    break
                rows.append(row)
            if more:
                break
        return {"exposures": rows, "has_more": more}

    # -- mutations ---------------------------------------------------------------------

    def mutate(self, caller, path, headers, raw, fields, execute, before_key=None):
        """The pipeline after the path ids: body (422) -> repeat (409/replay) -> stale_time
        -> state. Everything from the repeat check on is recorded under the key."""
        body = parse_json(raw)
        args = fields(body)
        key = headers.get("Idempotency-Key")
        if key is None or not 1 <= len(key) <= IDEM_KEY_MAX or not key.isprintable():
            raise invalid("Idempotency-Key must be 1 to 200 characters")
        if before_key:
            before_key(args)
        canon = canonical(body)
        seen = self.st.idem.get(caller, {}).get(key)
        if seen:
            if seen[0] == path and seen[1] == canon:
                return seen[2], seen[3]
            raise Refusal(409, "idempotency_key_reuse", "key used for another request")
        try:
            if args["day"] < self.st.day:
                raise Refusal(409, "stale_time", "day is before the highest accepted day")
            status, response, op = execute(args)
        except Refusal as r:
            status, response, op = r.status, r.payload(), None
        self.commit(op, [caller, key, path, canon, status, response])
        return status, response

    def do_releases(self, caller, params, query, headers, raw):
        def fields(body):
            body = need_object(body, ("package", "version", "day"), ("ecosystem", "requires"))
            eco = need_ecosystem(body)
            need_version(eco, body["version"])
            package = need_package(body["package"])
            requires = need_requires(eco, package, body.get("requires", []))
            return {"ecosystem": eco, "package": package, "version": body["version"],
                    "day": need_day(body["day"]), "requires": requires}

        def execute(a):
            order = vorder(a["ecosystem"], a["version"])
            if order in self.st.releases.get((a["ecosystem"], a["package"]), {}):
                raise Refusal(409, "already_released", "that version is already released")
            return 201, {"release": dict(a)}, ("release", a)
        return self.mutate(caller, "/releases", headers, raw, fields, execute)

    def do_yanks(self, caller, params, query, headers, raw):
        def fields(body):
            body = need_object(body, ("package", "version", "day"), ("ecosystem",))
            eco = need_ecosystem(body)
            need_version(eco, body["version"])
            return {"ecosystem": eco, "package": need_package(body["package"]),
                    "version": body["version"], "day": need_day(body["day"])}

        def execute(a):
            key = (a["ecosystem"], a["package"])
            order = vorder(key[0], a["version"])
            text = self.st.released_text(key, order)
            if text is None:
                raise Refusal(409, "unknown_release", "that version is not released")
            if order in self.st.yanks.get(key, {}):
                raise Refusal(409, "already_yanked", "that release is already yanked")
            op = {"ecosystem": key[0], "package": key[1], "version": text, "day": a["day"]}
            return 200, {"yank": dict(op)}, ("yank", op)
        return self.mutate(caller, "/yanks", headers, raw, fields, execute)

    def do_advisories_post(self, caller, params, query, headers, raw):
        def fields(body):
            body = need_object(body, ("advisory_id", "package", "ranges", "severity",
                                      "likelihood", "day"), ("ecosystem",))
            eco = need_ecosystem(body)
            ranges = body["ranges"]
            if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
                raise invalid("ranges must hold 1 to 10 ranges")
            clean = []
            for r in ranges:
                r = need_object(r, ("introduced", "fixed"))
                low = None if r["introduced"] is None else need_version(eco, r["introduced"])
                high = None if r["fixed"] is None else need_version(eco, r["fixed"])
                if low is not None and high is not None and not low < high:
                    raise invalid("introduced must be older than fixed")
                clean.append({"introduced": r["introduced"], "fixed": r["fixed"]})
            return {"advisory_id": need_id(body["advisory_id"]), "ecosystem": eco,
                    "package": need_package(body["package"]), "ranges": clean,
                    "severity": need_range(body["severity"], 0, 100, "severity"),
                    "likelihood": need_range(body["likelihood"], 0, 1000, "likelihood"),
                    "day": need_day(body["day"])}

        def execute(a):
            if a["advisory_id"] in self.st.advisories:
                raise Refusal(409, "already_exists", "advisory already exists")
            view = {"advisory_id": a["advisory_id"], "ecosystem": a["ecosystem"],
                    "package": a["package"], "ranges": a["ranges"], "severity": a["severity"],
                    "likelihood": a["likelihood"], "published_day": a["day"],
                    "exploited_day": None}
            return 201, {"advisory": view}, ("advisory", a)
        return self.mutate(caller, "/advisories", headers, raw, fields, execute)

    def do_exploited(self, caller, params, query, headers, raw):
        advisory_id = params[0]
        if advisory_id not in self.st.advisories:
            raise Refusal(404, "not_found", "no such advisory")

        def fields(body):
            body = need_object(body, ("day",))
            return {"advisory_id": advisory_id, "day": need_day(body["day"])}

        def execute(a):
            if self.st.advisories[advisory_id]["exploited_day"] is not None:
                raise Refusal(409, "already_exploited", "advisory already flagged")
            view = self.st.advisory_view(advisory_id)
            view["exploited_day"] = a["day"]
            return 200, {"advisory": view}, ("exploited", a)
        return self.mutate(caller, f"/advisories/{advisory_id}/exploited", headers, raw,
                           fields, execute)

    def do_scan(self, caller, params, query, headers, raw):
        dep_id = params[0]
        if dep_id not in self.st.deployments:
            raise Refusal(404, "not_found", "no such deployment")

        def fields(body):
            body = need_object(body, ("day", "packages"))
            if not isinstance(body["packages"], list):
                raise invalid("packages must be a list")
            seen, listed = set(), []
            for p in body["packages"]:
                p = need_object(p, ("package", "version"), ("ecosystem",))
                eco = need_ecosystem(p)
                name = need_package(p["package"])
                need_version(eco, p["version"])
                if (eco, name) in seen:
                    raise invalid("a package is listed twice")
                seen.add((eco, name))
                listed.append({"ecosystem": eco, "package": name, "version": p["version"]})
            return {"deployment_id": dep_id, "day": need_day(body["day"]),
                    "packages": listed}

        def execute(a):
            for p in a["packages"]:
                key = (p["ecosystem"], p["package"])
                if vorder(key[0], p["version"]) not in self.st.releases.get(key, {}):
                    raise Refusal(409, "unknown_release", "package and version not released")
            return 200, {"deployment": self.preview_scan(a)}, ("scan", a)
        return self.mutate(caller, f"/deployments/{dep_id}/scans", headers, raw, fields,
                           execute)

    def preview_scan(self, a: dict) -> dict:
        d = self.st.deployments[a["deployment_id"]]
        return {"deployment_id": a["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": [dict(p) for p in sorted(
                    a["packages"], key=lambda p: (p["ecosystem"], p["package"]))],
                "last_scan_day": a["day"]}

    def do_change(self, caller, params, query, headers, raw):
        dep_id = params[0]
        if dep_id not in self.st.deployments:
            raise Refusal(404, "not_found", "no such deployment")

        def fields(body):
            body = need_object(body, ("day",), ("criticality", "windows"))
            if "criticality" not in body and "windows" not in body:
                raise invalid("a change needs criticality or windows")
            out = {"deployment_id": dep_id, "day": need_day(body["day"])}
            if "criticality" in body:
                out["criticality"] = need_range(body["criticality"], 1, 5, "criticality")
            if "windows" in body:
                out["windows"] = need_windows(body["windows"])
            return out

        def execute(a):
            d = self.st.deployments[dep_id]
            view = self.st.deployment_view(dep_id)
            view["criticality"] = a.get("criticality", d["criticality"])
            view["windows"] = list(a.get("windows", d["windows"]))
            return 200, {"deployment": view}, ("change", a)
        return self.mutate(caller, f"/deployments/{dep_id}/changes", headers, raw, fields,
                           execute)

    def do_freezes(self, caller, params, query, headers, raw):
        def fields(body):
            body = need_object(body, ("deployment_id", "from", "until", "day"))
            day = need_day(body["day"])
            start = need_day(body["from"])
            until = need_day(body["until"])
            if start < day or until < start:
                raise invalid("from must be at least day, and until at least from")
            return {"deployment_id": need_id(body["deployment_id"]), "from": start,
                    "until": until, "day": day}

        def visible(a):
            self.visible_deployment(caller, a["deployment_id"])

        def execute(a):
            return 201, {"freeze": dict(a)}, ("freeze", a)
        return self.mutate(caller, "/freezes", headers, raw, fields, execute, visible)

    def do_tokens(self, caller, params, query, headers, raw):
        def fields(body):
            if not isinstance(body, dict):
                raise invalid("body must be an object")
            selectors = [k for k in ("team_id", "role", "feed", "scanner") if k in body]
            extra = set(body) - {"token", "day", "team_id", "role", "feed", "scanner"}
            if extra:
                raise invalid(f"unexpected field {sorted(extra)[0]}")
            if "token" not in body or "day" not in body:
                raise invalid("token and day are required")
            if not isinstance(body["token"], str) or not body["token"]:
                raise invalid("token must be a non-empty string")
            if selectors == ["team_id"]:
                who = ("team", need_id(body["team_id"]))
            elif selectors == ["role"] and body["role"] in ("feed", "scanner"):
                who = (body["role"], None)
            elif len(selectors) == 1 and selectors[0] in ("feed", "scanner") \
                    and body[selectors[0]] is True:
                who = (selectors[0], None)
            elif sorted(selectors) == ["role", "team_id"] and body["role"] == "team":
                who = ("team", need_id(body["team_id"]))
            else:
                raise invalid("name exactly one of team_id, role feed or scanner")
            echo = {k: body[k] for k in selectors}
            return {"who": who, "echo": echo, "token": body["token"],
                    "day": need_day(body["day"])}

        def execute(a):
            kind, team = a["who"]
            if kind == "team":
                if f"team:{team}" not in self.st.current:
                    raise Refusal(404, "not_found", "no such team")
                caller_id = f"team:{team}"
            else:
                caller_id = kind
            if a["token"] in self.st.held:
                raise Refusal(409, "token_taken", "token is or was held")
            op = ("token", {"caller": caller_id, "token": a["token"], "day": a["day"]})
            return 200, {"token": {**a["echo"], "day": a["day"]}}, op
        return self.mutate(caller, "/tokens", headers, raw, fields, execute)

    def do_plans(self, caller, params, query, headers, raw):
        def fields(body):
            body = need_object(body, ("day", "slots"))
            return {"day": need_day(body["day"]),
                    "slots": need_range(body["slots"], 0, 1000, "slots")}

        def execute(a):
            if a["day"] in self.st.plans:
                raise Refusal(409, "already_planned", "a plan exists for that day")
            upgrades = make_plan(self.st, a["day"], a["slots"])
            plan = {"day": a["day"], "slots": a["slots"], "upgrades": upgrades}
            return 201, {"plan": plan}, ("plan", plan)
        return self.mutate(caller, "/plans", headers, raw, fields, execute)


def digest(state) -> str:
    return hashlib.sha256(canonical(state).encode()).hexdigest()


ROUTES = [(m, re.compile(p), n, r) for m, p, n, r in (
    ("POST", r"/tokens", "tokens", {"ops"}),
    ("POST", r"/releases", "releases", {"feed"}),
    ("POST", r"/yanks", "yanks", {"feed"}),
    ("POST", r"/freezes", "freezes", {"ops", "team"}),
    ("POST", r"/advisories", "advisories_post", {"feed"}),
    ("POST", r"/advisories/([^/]+)/exploited", "exploited", {"feed"}),
    ("GET", r"/advisories/([^/]+)", "advisory_get", {"ops"}),
    ("POST", r"/deployments/([^/]+)/scans", "scan", {"scanner"}),
    ("POST", r"/deployments/([^/]+)/changes", "change", {"ops"}),
    ("GET", r"/deployments/([^/]+)", "deployment_get", {"ops", "team"}),
    ("GET", r"/exposures", "exposures", {"ops", "team"}),
    ("GET", r"/summary", "summary", {"ops"}),
    ("POST", r"/plans", "plans", {"ops"}),
)]


# ---- HTTP -------------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    app: App

    def log_message(self, *args):
        pass

    def serve(self, method: str) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            status, payload, seq = self.app.handle(method, self.path, self.headers, raw)
            self.app.journal.wait(seq)
        except Exception as exc:  # never leave a client hanging
            sys.stderr.write(f"internal error: {exc!r}\n")
            status, payload = 500, {"error": {"code": "internal_error",
                                              "message": "internal error"}}
        content_type = "application/json"
        if isinstance(payload, Raw):
            body, content_type = payload.body, payload.content_type
        elif payload is None:
            body = b""
        else:
            body = json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        self.serve("GET")

    def do_POST(self):
        self.serve("POST")

    def do_PUT(self):
        self.serve("PUT")

    def do_DELETE(self):
        self.serve("DELETE")

    def do_PATCH(self):
        self.serve("PATCH")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256
    allow_reuse_address = True


def main() -> None:
    try:
        port = int(os.environ.get("PORT") or 8080)
    except ValueError:
        port = 8080
    Handler.app = App(os.environ.get("DATA_DIR", "/data"))
    server = Server(("0.0.0.0", port), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
