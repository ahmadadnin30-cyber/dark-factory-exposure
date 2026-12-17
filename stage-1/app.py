"""Exposure service, stage 1.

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
import json
import math
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
PACKAGE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
FORMAT = "exposure-state/1"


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


def vparse(text):
    """A version as a tuple of ints, or None when `text` is not a version."""
    if not isinstance(text, str):
        return None
    found = VERSION_RE.fullmatch(text)
    return tuple(int(p) for p in found.groups()) if found else None


def vstr(t) -> str:
    return f"{t[0]}.{t[1]}.{t[2]}"


def need_version(x):
    t = vparse(x)
    if t is None:
        raise invalid("not a version")
    return t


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


# ---- the state --------------------------------------------------------------------------

class State:
    """Everything the service knows. `apply_*` are the only mutators; each is deterministic
    given its arguments, so the journal can replay them."""

    def __init__(self):
        self.config = None          # the reset body
        self.token_of: dict = {}    # token -> caller id
        self.current: dict = {}     # caller id -> its token
        self.held: set = set()      # every token ever held
        self.deployments: dict = {}
        self.releases: dict = {}    # package -> {version: day}
        self.versions: dict = {}    # package -> sorted list of version tuples
        self.advisories: dict = {}
        self.by_package: dict = {}  # package -> [advisory ids]
        self.runs: dict = {}        # package -> {deployment id: version tuple}
        self.exposures: dict = {}   # deployment id -> {advisory id: exposure}
        self.plans: dict = {}       # day -> plan
        self.day = 0
        self.idem: dict = {}        # caller id -> {key: [path, canon, status, response]}
        self.changes: list = []
        self.token_log: list = []
        self._order = None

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

    def covers(self, advisory: dict, t: tuple) -> bool:
        for low, fixed in advisory["_r"]:
            if (low is None or t >= low) and (fixed is None or t < fixed):
                return True
        return False

    def fix_by(self, advisory_id: str, opened: int) -> int:
        return opened + band(self.advisories[advisory_id]["severity"])

    # -- mutators ---------------------------------------------------------------------

    def raise_day(self, day: int) -> None:
        if day > self.day:
            self.day = day

    def apply_release(self, a: dict) -> None:
        by_version = self.releases.setdefault(a["package"], {})
        by_version[a["version"]] = a["day"]
        bisect.insort(self.versions.setdefault(a["package"], []), vparse(a["version"]))
        self.raise_day(a["day"])

    def apply_advisory(self, a: dict) -> None:
        adv = {"advisory_id": a["advisory_id"], "package": a["package"],
               "ranges": a["ranges"], "severity": a["severity"],
               "likelihood": a["likelihood"], "published_day": a["day"],
               "exploited_day": None}
        self.attach(adv)
        self.advisories[adv["advisory_id"]] = adv
        self.by_package.setdefault(adv["package"], []).append(adv["advisory_id"])
        for dep_id, t in self.runs.get(adv["package"], {}).items():
            if self.covers(adv, t):
                self.open_exposure(dep_id, adv["advisory_id"], adv["package"], t, a["day"])
        self.raise_day(a["day"])

    @staticmethod
    def attach(adv: dict) -> None:
        adv["_r"] = [(vparse(r["introduced"]), vparse(r["fixed"])) for r in adv["ranges"]]

    def open_exposure(self, dep_id, advisory_id, package, t, day) -> None:
        self.exposures.setdefault(dep_id, {})[advisory_id] = {
            "package": package, "version": vstr(t), "opened_day": day,
            "fix_by": self.fix_by(advisory_id, day)}
        self._order = None

    def apply_exploited(self, a: dict) -> None:
        self.advisories[a["advisory_id"]]["exploited_day"] = a["day"]
        self.raise_day(a["day"])

    def apply_scan(self, a: dict) -> None:
        dep_id, day = a["deployment_id"], a["day"]
        dep = self.deployments[dep_id]
        for package in dep["packages"]:
            self.runs.get(package, {}).pop(dep_id, None)
        dep["packages"] = {p["package"]: p["version"] for p in a["packages"]}
        dep["last_scan_day"] = day
        holding = {}
        for package, version in dep["packages"].items():
            t = vparse(version)
            self.runs.setdefault(package, {})[dep_id] = t
            for advisory_id in self.by_package.get(package, ()):
                if self.covers(self.advisories[advisory_id], t):
                    holding[advisory_id] = (package, t)
        held = self.exposures.setdefault(dep_id, {})
        for advisory_id in [x for x in held if x not in holding]:
            del held[advisory_id]
            self._order = None
        for advisory_id, (package, t) in holding.items():
            if advisory_id in held:
                held[advisory_id]["version"] = vstr(t)
            else:
                self.open_exposure(dep_id, advisory_id, package, t, day)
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
        self.raise_day(a["day"])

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
                "packages": [{"package": p, "version": d["packages"][p]}
                             for p in sorted(d["packages"])],
                "last_scan_day": d["last_scan_day"]}

    def advisory_view(self, advisory_id: str) -> dict:
        a = self.advisories[advisory_id]
        return {k: a[k] for k in ("advisory_id", "package", "ranges", "severity",
                                  "likelihood", "published_day", "exploited_day")}

    def exposure_view(self, dep_id: str, advisory_id: str) -> dict:
        e = self.exposures[dep_id][advisory_id]
        a = self.advisories[advisory_id]
        return {"deployment_id": dep_id, "advisory_id": advisory_id, "package": e["package"],
                "version": e["version"], "opened_day": e["opened_day"], "fix_by": e["fix_by"],
                "exploited": a["exploited_day"] is not None, "overdue": self.day > e["fix_by"]}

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
            "deployments": self.deployments,
            "releases": self.releases,
            "advisories": {k: {f: v for f, v in a.items() if f != "_r"}
                           for k, a in self.advisories.items()},
            "exposures": [{"deployment_id": d, "advisory_id": a, **self.exposures[d][a]}
                          for d, a in self.order()],
            "plans": {str(k): v for k, v in self.plans.items()},
            "day": self.day,
            "idem": self.idem,
            "changes": self.changes,
            "token_log": self.token_log,
        }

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
        st.deployments = doc["deployments"]
        for dep in st.deployments.values():
            for package, version in dep["packages"].items():
                if vparse(version) is None:
                    raise ValueError("version")
        for package, by_version in doc["releases"].items():
            st.releases[package] = dict(by_version)
            st.versions[package] = sorted(vparse(v) for v in by_version)
            if None in st.versions[package]:
                raise ValueError("version")
        for advisory_id, a in doc["advisories"].items():
            adv = dict(a)
            st.attach(adv)
            st.advisories[advisory_id] = adv
            st.by_package.setdefault(adv["package"], []).append(advisory_id)
        for dep_id, dep in st.deployments.items():
            for package, version in dep["packages"].items():
                st.runs.setdefault(package, {})[dep_id] = vparse(version)
        for e in doc["exposures"]:
            st.exposures.setdefault(e["deployment_id"], {})[e["advisory_id"]] = {
                k: e[k] for k in ("package", "version", "opened_day", "fix_by")}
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
        for dep in self.deployments.values():
            if dep["team_id"] is None or f"team:{dep['team_id']}" not in self.current:
                raise ValueError("team")
        for dep_id, held in self.exposures.items():
            if dep_id not in self.deployments:
                raise ValueError("deployment")
            for advisory_id, e in held.items():
                adv = self.advisories[advisory_id]
                t = vparse(self.deployments[dep_id]["packages"].get(adv["package"]))
                if t is None or not self.covers(adv, t) or e["version"] != vstr(t) \
                        or e["fix_by"] != self.fix_by(advisory_id, e["opened_day"]):
                    raise ValueError("exposure")
        for dep_id, dep in self.deployments.items():
            for package, version in dep["packages"].items():
                if version not in self.releases.get(package, {}):
                    raise ValueError("release")
                t = vparse(version)
                for advisory_id in self.by_package.get(package, ()):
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

def make_plan(st: State, day: int, slots: int) -> list:
    """Choose today's upgrades. Rules 3 and 4 are met by construction: only windowed
    deployments, only packages they run, one upgrade per pair, only released newer versions,
    and no pair with a closing option is left out while slots remain. Within that, pairs are
    ranked by the loss avoided until their deployment's next window, and each pair moves to
    the newest version of the best segment: the one that leaves the least weight behind."""
    if slots <= 0:
        return []
    hazard: dict = {}

    def factor(advisory_id: str, j: int) -> float:
        """Expected multiplier for exploitation on day+j."""
        a = st.advisories[advisory_id]
        if a["exploited_day"] is not None:
            return 10.0
        key = (advisory_id, j)
        if key not in hazard:
            like = a["likelihood"] / 1000
            alive = math.exp(-max(0, day - a["published_day"]) / 10)
            denom = 1 - like + like * alive
            residual = like * alive / denom if denom > 0 else 0.0
            hazard[key] = 1 + 9 * residual * (1 - math.exp(-(j + 1) / 10))
        return hazard[key]

    segments: dict = {}

    def segments_of(package: str) -> list:
        """[(newest version of a run of versions with the same advisories, covering ids)]."""
        if package not in segments:
            out: list = []
            for t in st.versions.get(package, ()):
                cover = frozenset(a for a in st.by_package.get(package, ())
                                  if st.covers(st.advisories[a], t))
                if out and out[-1][1] == cover:
                    out[-1] = (t, cover)
                else:
                    out.append((t, cover))
            segments[package] = out
        return segments[package]

    ranked = []
    for dep_id in sorted(st.exposures):
        dep = st.deployments[dep_id]
        if day % 7 not in dep["windows"]:
            continue
        gap = next(k for k in range(1, 8) if (day + k) % 7 in dep["windows"])
        crit = dep["criticality"]
        groups: dict = {}
        for advisory_id, e in st.exposures[dep_id].items():
            groups.setdefault(e["package"], {})[advisory_id] = e
        for package in sorted(groups):
            exposed = groups[package]
            running = vparse(dep["packages"][package])
            held_cost = {}
            for advisory_id, e in exposed.items():
                sev = st.advisories[advisory_id]["severity"]
                held_cost[advisory_id] = crit * sev * sum(
                    factor(advisory_id, j) * (5 if day + j > e["fix_by"] else 1)
                    for j in range(gap))
            best = None
            closable = False
            for t, cover in segments_of(package):
                if t <= running:
                    continue
                gain = sum(c for a, c in held_cost.items() if a not in cover)
                closable = closable or any(a not in cover for a in exposed)
                new = sum(crit * st.advisories[a]["severity"]
                          * sum(factor(a, j) for j in range(gap))
                          for a in cover if a not in exposed)
                key = (gain - new, any(a not in cover for a in exposed), t)
                if best is None or key > best:
                    best = key
            if closable:
                ranked.append((-best[0], dep_id, package, best[2]))
    ranked.sort()
    return [{"deployment_id": d, "package": p, "version": vstr(t)}
            for _, d, p, t in ranked[:slots]]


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
                self.st = State.from_reset(record["op"][1])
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
                    or doc["format"] != FORMAT or doc["sha256"] != digest(doc["state"]):
                raise ValueError("not an export")
            st = State.load(doc["state"])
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

    def do_deployment_get(self, caller, params, query, headers, raw):
        self.visible_deployment(caller, params[0])
        return 200, {"deployment": self.st.deployment_view(params[0])}

    def do_advisory_get(self, caller, params, query, headers, raw):
        if params[0] not in self.st.advisories:
            raise Refusal(404, "not_found", "no such advisory")
        return 200, {"advisory": self.st.advisory_view(params[0])}

    def do_summary(self, caller, params, query, headers, raw):
        return 200, self.st.summary()

    def do_exposures(self, caller, params, query, headers, raw):
        args = dict(parse_qsl(query, keep_blank_values=True))
        only = args.get("deployment_id")
        if only is not None:
            self.visible_deployment(caller, only)
        limit = 100
        if "limit" in args:
            text = args["limit"]
            if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= 500:
                raise invalid("limit must be an integer from 1 to 500")
            limit = int(text)
        after = None
        if "after" in args:
            pair = args["after"].split("/")
            if len(pair) != 2 or not all(ID_RE.fullmatch(p) for p in pair):
                raise invalid("after must be <deployment_id>/<advisory_id>")
            after = tuple(pair)
        st = self.st
        order = st.order()
        start = bisect.bisect_right(order, after) if after else 0
        if only is not None:
            start = max(start, bisect.bisect_left(order, (only, "")))
        team = caller[5:] if caller.startswith("team:") else None
        rows, more = [], False
        for i in range(start, len(order)):
            dep_id, advisory_id = order[i]
            if only is not None and dep_id != only:
                if dep_id > only:
                    break
                continue
            if team is not None and st.deployments[dep_id]["team_id"] != team:
                continue
            if len(rows) == limit:
                more = True
                break
            rows.append(st.exposure_view(dep_id, advisory_id))
        return 200, {"exposures": rows, "has_more": more}

    # -- mutations ---------------------------------------------------------------------

    def mutate(self, caller, path, headers, raw, fields, execute):
        """The pipeline after the path ids: body (422) -> repeat (409/replay) -> stale_time
        -> state. Everything from the repeat check on is recorded under the key."""
        body = parse_json(raw)
        args = fields(body)
        key = headers.get("Idempotency-Key")
        if key is None or not 1 <= len(key) <= IDEM_KEY_MAX or not key.isprintable():
            raise invalid("Idempotency-Key must be 1 to 200 characters")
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
            body = need_object(body, ("package", "version", "day"))
            need_version(body["version"])
            return {"package": need_package(body["package"]), "version": body["version"],
                    "day": need_day(body["day"])}

        def execute(a):
            if a["version"] in self.st.releases.get(a["package"], {}):
                raise Refusal(409, "already_released", "package and version already released")
            return 201, {"release": dict(a)}, ("release", a)
        return self.mutate(caller, "/releases", headers, raw, fields, execute)

    def do_advisories_post(self, caller, params, query, headers, raw):
        def fields(body):
            body = need_object(body, ("advisory_id", "package", "ranges", "severity",
                                      "likelihood", "day"))
            ranges = body["ranges"]
            if not isinstance(ranges, list) or not 1 <= len(ranges) <= 10:
                raise invalid("ranges must hold 1 to 10 ranges")
            clean = []
            for r in ranges:
                r = need_object(r, ("introduced", "fixed"))
                low = None if r["introduced"] is None else need_version(r["introduced"])
                high = None if r["fixed"] is None else need_version(r["fixed"])
                if low is not None and high is not None and not low < high:
                    raise invalid("introduced must be older than fixed")
                clean.append({"introduced": r["introduced"], "fixed": r["fixed"]})
            return {"advisory_id": need_id(body["advisory_id"]),
                    "package": need_package(body["package"]), "ranges": clean,
                    "severity": need_range(body["severity"], 0, 100, "severity"),
                    "likelihood": need_range(body["likelihood"], 0, 1000, "likelihood"),
                    "day": need_day(body["day"])}

        def execute(a):
            if a["advisory_id"] in self.st.advisories:
                raise Refusal(409, "already_exists", "advisory already exists")
            view = {"advisory_id": a["advisory_id"], "package": a["package"],
                    "ranges": a["ranges"], "severity": a["severity"],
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
                p = need_object(p, ("package", "version"))
                name = need_package(p["package"])
                need_version(p["version"])
                if name in seen:
                    raise invalid("a package is listed twice")
                seen.add(name)
                listed.append({"package": name, "version": p["version"]})
            return {"deployment_id": dep_id, "day": need_day(body["day"]),
                    "packages": listed}

        def execute(a):
            for p in a["packages"]:
                if p["version"] not in self.st.releases.get(p["package"], {}):
                    raise Refusal(409, "unknown_release", "package and version not released")
            return 200, {"deployment": self.preview_scan(a)}, ("scan", a)
        return self.mutate(caller, f"/deployments/{dep_id}/scans", headers, raw, fields,
                           execute)

    def preview_scan(self, a: dict) -> dict:
        d = self.st.deployments[a["deployment_id"]]
        return {"deployment_id": a["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": [{"package": p["package"], "version": p["version"]}
                             for p in sorted(a["packages"], key=lambda p: p["package"])],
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
        body = b"" if payload is None else json.dumps(payload, separators=(",", ":")).encode()
        self.send_response(status)
        if body:
            self.send_header("Content-Type", "application/json")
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
