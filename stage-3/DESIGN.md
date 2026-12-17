# Exposure stage 1 — design

Engineer owns language/framework choice. Recommendation: Python 3.12, stdlib only (`http.server.ThreadingHTTPServer`, HTTP/1.1 keep-alive, `request_queue_size=256`) or asyncio; hand-written validation so every 422/404/409 is under our control (no framework auto-422s). Single process.

## 1. Concurrency
One global `threading.Lock` around every request that touches state (reads too). Under the lock: auth → validate → idempotency → stale → apply → append WAL + fsync → build response. Reads take the lock too, so no GET ever returns data that a crash could un-do. Work per request is small (see §6), 50 concurrent is fine.

## 2. Data model (in memory, rebuilt from disk at start)
- `callers`: token → ("feed"|"scanner"|"ops"|("team", team_id)); `held_tokens`: set of every token ever held (reset tokens + every rotated-away one).
- `deployments[id]`: team_id, criticality, windows (as given), `packages: {pkg: version_tuple}`, last_scan_day.
- `releases[pkg]`: set/sorted list of version tuples (+ day); `released_pairs`.
- `advisories[id]`: package, ranges [(intro|None, fixed|None) tuples], severity, likelihood, published_day, exploited_day; index `adv_by_pkg[pkg]`.
- `exposures[(dep_id, adv_id)]` = {opened_day, version}; the key exists only while open. fix_by derived from advisory.severity + opened_day (store it too). Also index `exp_by_dep[dep]`.
- `plans[day]` = response body; `highest_day`.
- `idem[(caller_name, key)]` = (method+path, canonical body JSON, status, response body). caller_name ∈ feed/scanner/ops.
- Versions internally as `(int,int,int)`; strings only at I/O.

## 3. Request pipeline (order is a requirement — R23)
1. Route match (`/health`, `/_test/*` skip auth).
2. Token → caller (401). 3. Caller allowed for method+route (403). 4. Path/query ids exist and are visible to this caller (404; other team's deployment = 404). 5. Parse + validate body, headers incl. `Idempotency-Key` (422). 6. If key seen for this caller: same path+body → replay stored response; else 409 idempotency_key_reuse. 7. `day < highest` → 409 stale_time (record). 8. State checks (already_*, unknown_release, unknown team…) (record). 9. Apply, raise `highest_day` to `day`.
Steps 7-9 outputs (incl. refusals) are stored in `idem` and in the WAL. Compare bodies via `json.dumps(obj, sort_keys=True, separators=(",",":"))` of the parsed body (distinguishes `true` vs `1`).

## 4. Validation helpers (pitfalls)
- int check: `type(x) is int` (bool is an int subclass in Python!). Reject floats such as `5.0`. Parse JSON with `parse_constant` raising (NaN/Infinity) and require a dict body.
- Regexes via `re.fullmatch` (Python `$` accepts a trailing `\n`). Version regex `(0|[1-9][0-9]{0,8})` ×3.
- Unknown-key check on every object: top-level body, `ranges[i]`, `packages[i]`, reset `teams[i]`/`deployments[i]`.
- Query params of `GET /exposures`: `limit` must be a plain decimal int string 1..500; `after` = `id/id`, both match id regex, exactly one `/`.
- Empty POST body where a body is required → 422.

## 5. Durability (R10)
Append-only WAL `/data/wal.jsonl` plus compaction snapshot. 
- Record per accepted mutation (2xx) AND per recorded refusal: `{"seq":n,"caller":"ops","method","path","key","body","status","resp","crc"}`; reset/import write one `{"type":"snapshot","state":{…full export…}}` record. 
- Write order under the lock: compute response → apply to memory → `write()+flush()+os.fsync(fd)` → send HTTP response. Crash anywhere before fsync means no response was sent, so nothing to honour. Create file + `fsync` the directory once.
- Replay at startup: read lines, drop a torn/CRC-bad TAIL record only, rebuild state. Replay either re-executes the pure `apply(state, caller, method, path, body)` function (deterministic: day comes from the request, never a clock) or applies stored deltas; either way verify status equals the logged one. Log the caller NAME, not the token (tokens rotate).
- Compaction: at startup, if WAL > ~20 MB or contains a snapshot, rewrite as one snapshot record to `wal.tmp`, fsync, `rename`, fsync dir. Reset/import may also just replace the file the same way.
- Readiness: `/health` only after replay done. Volume: `VOLUME /data`; state dir configurable by env, default `/data`.

## 6. Core algorithms
Exposure maintenance (single function `reconcile(dep, day)`): for each package the deployment runs, for each advisory in `adv_by_pkg[pkg]`, `holds = any(inside(v, r) for r in ranges)`; compare with open set for (dep, adv): open new (opened_day=day, fix_by by severity), close (delete), or keep and update `version`. Called for the deployment after a scan; for advisory publication iterate deployments running that package (use `pkg → deployments` index or just loop 300 deployments). Closing = delete (history not needed; re-open creates a new record).
`GET /exposures`: collect (filtered by team/deployment), sort by (dep_id, adv_id) (Python str order = codepoint order), apply `after` with `>` on the tuple, slice `limit`+1 for has_more.
`weight(exp, d)` as §11 using the deployment's CURRENT criticality. `/summary`: single pass.
Complexity: plan over ≤300 deployments × ≤30 packages × ≤~30 versions × few advisories — milliseconds. Pre-index releases per package as sorted lists.

## 7. Tokens (§5 ambiguity — settled)
Spec text is garbled; accept exactly one selector among: `team_id` (string) → team token; `role` ∈ {"feed","scanner"} (alone) → that role; `feed: true` / `scanner: true` → that role; `role: "team"` together with `team_id` also accepted. Plus required `token` (non-empty string) and `day`. Any other combination/field → 422. Response echoes the selector as sent + day: `{"token":{"team_id":"t1","day":12}}` / `{"token":{"role":"feed","day":12}}` / `{"token":{"feed":true,"day":12}}`. Order: unknown `team_id` → 404 at STATE stage (after stale); `token ∈ held_tokens` → 409 token_taken (same stage, check team first, then token). Swapping updates `callers`, adds new token to `held_tokens`; old token → 401.

## 8. Export / import
Export = full state JSON + `"format":"exposure-state/1"` + sha256 of the canonical state payload. Includes: teams/deployments (current values) and current tokens, `held_tokens`, releases (with day), advisories, scans (packages + last_scan_day), open exposures, plans (full response), highest_day, idem table. Import: parse → check marker + checksum + structural validation + referential integrity (deployments→teams, exposures→deployment/advisory, plan day etc.) ALL on a scratch object; only then swap + write snapshot to WAL + fsync → 204. Anything else → 422 untouched. Changes need no separate log (deployment record holds current values).

## 9. Planner (quality; correctness first)
Hard rules R03–R05 first, then rank. Algorithm for plan on day `d`, `slots`:
1. Candidates = (dep, pkg) for deployments with `d%7 ∈ windows`, pkg run, and ≥1 open exposure on that (dep,pkg); skip if dep+pkg planned already (can't be — one plan/day, one entry per pair).
2. For each candidate pick target version v among released versions > running that closes ≥1 of the pair's open exposures. Choose the v minimising residual weight on that package after the move: Σ over advisories of pkg holding at v of weight (existing open exposures kept at their current weight; NEW exposures opened by v count at fresh weight crit×sev×(10 if exploited)). Tie → OLDEST such v (as §14). This beats §14 because one upgrade closes ALL exposures on the pair (not just the ranked advisory), and avoids stepping into another advisory's range.
3. Value = Σ weight of exposures closed − weight of exposures opened by v. Score for ordering = value summed over the horizon until the deployment's next window: `gap` = days until next day in its windows after `d` (1..7); score ≈ Σ_{j=0}^{gap-1} (weight of the closed exposures on day d+j, counting the ×5 at fix_by crossing and ×10 if exploited) − same for opened. Rationale: skipping a deployment today costs the weight for every day until its next chance, so rarely-windowed deployments with big weight go first; daily-window ones can wait. Sort by score desc, tie dep_id asc, then package asc.
4. Take in order until `slots` reached. Candidates with non-positive score still included last (R05 requires any closing upgrade be used if slots remain).
Fallback if time permits not required. Do NOT skip any closing candidate while slots remain.

## 10. Layout and build
```
stage-1/Dockerfile  RUN.md  DESIGN.md  CHECKLIST.md
stage-1/app/{main.py (server+routing), validate.py, state.py (model + apply), wal.py, planner.py}
```
Dockerfile: `FROM python:3.12-slim`, copy app, `ENV DATA_DIR=/data`, `VOLUME /data`, `CMD ["python","-m","app.main"]` reading `PORT` (default 8080), bind 0.0.0.0, `PYTHONUNBUFFERED=1`. RUN.md: `docker build -t exposure . && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure`.

---
# Stage 2 design delta (stage-1 design above still applies)

## 1. Package identity and versions
- Internal package key = `(ecosystem, name)` everywhere (releases, `by_package`, `runs`, exposures, plan groups, idem). Views always emit `ecosystem` beside `package`.
- Per-ecosystem `parse(text) -> key` (None if invalid or len>64). The key is a plain Python tuple such that **tuple equality ⇔ same version and tuple `<` ⇔ older**. Everything (sorted release lists, `covers`, `already_released`, `unknown_release`, "newer than running", yank lookup) works on keys, never on text. Store the text beside the key (`releases[pkg] = {key: (text, day)}`; deployment packages `{pkg: (text, key)}`; exposure `version` = text of latest scan).
- plain: `(maj,min,pat)`.
- wren: regex `(N)\.(N)\.(N)(?:-(ID(?:\.ID)*))?(?:\+(ID(?:\.ID)*))?`, `ID=[0-9A-Za-z-]+`, N=`0|[1-9][0-9]{0,8}`. Pre-release id all digits → must match N (else invalid). key = `(maj,min,pat, (1,) if no pre else (0, ids))`, id → numeric `(1,n,"")`, alnum `(0,0,s)` (numeric NEWER than alnum — literal spec; Reviewer's vectors agree). Prefix-shorter older = tuple order. Build dropped.
- heron: `(?:(N)!)?(N(?:\.N){0,4})(?:(a|b|rc)(N)|\.(post|dev)(N))?` fullmatch. key = `(epoch, release_without_trailing_zeros, rank, num)`, rank dev0 a1 b2 rc3 none4 post5 (none→num 0). Stripped-tuple compare equals zero-padded compare.
- crane: `(?:(N):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?` fullmatch; no other `:`/`-`. Every digit run ≤9 chars (check with `re.findall(r'\d+')`). part-key: split with `re.findall(r'([^0-9]*)([0-9]*)', s)` (drop final empty match) into pairs `(ndkey, int(digits or 0))`, `ndkey = tuple(rank(c)) + (0,)` with rank `~`=-1, letters=`ord(c)`, `.`=200, `+`=300 (NOT ASCII order). Zero pair Z=`((0,),0)`; strip trailing Z's then append one Z terminator, so shorter strings pad with "end of run"/0 correctly (`1`>`1~`, `1.0`<`1.0.0`). key=`(epoch, part_key(upstream), part_key(revision or "0"))`.
- Test vectors: Reviewer's `/home/adnin/darkfactory/band-work/reviewer/ref_cmp.py` + `api_cmp_probe.py` (independent of this design) — run them; also the examples in CHECKLIST S11–S13.

## 2. Validation changes
- `ecosystem`: `type(x) is str and x in ECOSYSTEMS`; absent → "plain"; `null` → 422. Apply in release, advisory, scan entries (need_object optional key), yank, and `?ecosystem=` query (empty string 422).
- Version validated in the package's ecosystem; for ranges in the advisory's ecosystem, `introduced < fixed` by key (equal ⇒ 422).
- Unknown-key rule unchanged (new optional key `ecosystem` only).

## 3. Yanks and freezes
- `state.yanked: set[(pkg, key)]`; `state.freezes: dict[dep_id] -> list[(from, until, day)]`. `frozen(dep, d) = any(f<=d<=u)`.
- `POST /yanks` roles {feed}, route fields `ecosystem?,package,version,day`; execute: lookup `releases[pkg].get(key)` → else 409 unknown_release; in yanked → 409 already_yanked; ok → 200 `{"yank":{ecosystem,package,version: release text,day}}`.
- `POST /freezes` roles {team, ops}. Body parse+validate (`deployment_id` id regex, `from`,`until`,`day` ints ≥0, from≥day, until≥from); then deployment lookup (404; other team's → 404 for team callers) — judgement call: placed right after body validation and before key replay, like a path id. Then standard key/stale; apply; 201.
- Journal ops `yank`, `freeze` through the same `commit`; export/import and `State.check` include them.

## 4. Planner with slots (replace stage-1 `make_plan`)
Eligible deployment on day d: `d%7 ∈ windows` and not frozen. Candidate version set per package: non-yanked released versions, grouped into "segments" (consecutive versions covered by the same advisory set; newest non-yanked member of each segment is the representative) — representatives only needed.
For each eligible `(dep, pkg)` with ≥1 open exposure on pkg and each representative `v > running` (by key): `closes` = any exposure advisory not covering v; `val(dep,pkg,v)` = stage-1 score (horizon-weighted closed weight − newly opened weight). Only `closes` options are "closing candidates".
Greedy over GROUPS (non-plain: `(pkg, v)`; plain: `(dep, pkg, v)` singleton, i.e. its own slot): marginal gain of a group = Σ over its deployments of `max(0, val − current assigned val)` where a deployment currently assigned (in a chosen group) counts only the improvement; pick the best group with ≥1 closing member; repeat until `slots` groups are chosen or no group has a closing member (rule 4: never stop earlier). Use lazy greedy (priority queue; marginal gains only shrink) — 300 deployments × ≤30 packages × few segments is cheap, but keep the O(slots × groups) naive loop out of the 1 s budget. After the loop: assign each (dep,pkg) to its best chosen group, drop groups left empty (then continue picking if slots free), and add **free riders** (closing members of already-chosen groups) even with slots full. Emit one upgrade per (dep,pkg) with the release's own text. Sort `upgrades` by (deployment_id, ecosystem, package) for determinism.
Hard checks to unit-test: groups ≤ slots; ≤1 per (dep,pkg); every upgrade strictly newer, released, not yanked; windows/frozen; maximality (brute force: no closing candidate that fits is left when groups < slots).

## 5. Export / import
- Export `format = "exposure-state/2"` (+ sha256 as before) including yanks and freezes; ecosystem-aware.
- Import accepts `/2` and `/1`. For `/1`: verify marker + sha256 over the v1 state exactly as stage 1 did, then migrate on a scratch dict: releases `pkg → {version: day}` → `("plain",pkg)`; advisories/exposures/deployments.packages/plans gain `ecosystem:"plain"`; yanks/freezes empty; **idem table copied verbatim** (stored responses must not gain ecosystem); then the normal `State.load` + `check()`. Reject anything else with 422, state untouched. Journal the migrated v2 dump.

## 6. Dashboard
`GET /dashboard` (no auth; before auth/route table) returns `text/html; charset=utf-8`, single inline `<script>`/`<style>`, no external URLs. DOM sketch: `dashboard-token` input, `dashboard-open`, `dashboard-refresh` buttons, `dashboard-error` div (hidden/removed by default), a `<section hidden>` wrapping the five `summary-*` spans and `exposures-ecosystem` select + `exposures` container (the select may stay visible, but nothing named `summary-*`/`exposure-*` before success; safest: hide the whole fleet section). `load(token, eco)`: `fetch('/summary')` and `fetch('/exposures?limit=50' + (eco ? '&ecosystem='+eco : ''))` with the Bearer header; if either is 401/403 → show error text, clear + hide the fleet section, do not render partial data; else fill with `textContent`, `String(n)` for ints, build rows (`div[data-testid="exposure-<dep>/<adv>"]` + four child spans). `select.onchange` → reload using the token in the input. `refresh` → reload with current input value and select value. Row state: `exploited` ? 'exploited' : `overdue` ? 'overdue' : 'open'. Do not use innerHTML with data.

## 7. Layout
Keep single-file `app.py` or split `versions.py` (comparators), `planner.py`, `dashboard.py` if easier. Dockerfile/RUN.md unchanged. Do not touch `stage-1/`.

---
# Stage 3 design delta (stage-1/2 design above still applies)

## 1. Requirements
- Release record: `{ecosystem, package, version, day, requires}`; `requires` = list of `{package, range:{introduced,fixed}}` as published; also keep a parsed form `req_parsed[release] = [(pkg_name, low_key|None, high_key|None)]` for fast checks. Validation in `do_releases.fields`: `need_object(body, (...), ("ecosystem","requires"))`; `requires` list ≤ 10; entries `need_object(e, ("package","range"))`; range via the same helper as advisory ranges (both keys required, introduced < fixed); name != own package; no duplicate names. Journal op `release` carries `requires`.
- `requirement(dep, A) -> list` = parsed requires of the release of A's running version (same-version lookup `releases[(eco,A)][order]`).
- Helpers per deployment context (`ctx(dep, assign)` where `assign` maps pkg-key → new (order, text) for a hypothetical set; final running map `R' = running overlaid with assign`):
  - `requires_of(p)` = listed requirements of release(p, R'[p]) (all in same ecosystem as p).
  - `holds(req, R')` = `R'.get((eco, req.pkg))` exists and low ≤ v < high.
  - `violations(assign)` = for every p in R' with requires: for each req of p: enforced iff p ∈ assign OR (eco,req.pkg) ∈ assign; violated iff not holds. (Requirements between two non-upgraded packages are ignored.) Valid ⇔ no violations.

## 2. `via` (state-time function of the package set)
For a deployment's running map R (pkg-key → release): edges `A → B` iff A's release lists B and B ∈ R (listing only; range irrelevant). `required = {B}` over all edges; top = R − required. For an exposure package E: reverse-BFS from E over predecessors with a visited set; `via = sorted(name for p in reached if p in top)` (reached includes E itself). Cycles with no top ⇒ []. Compute `via_of(R)` once per scan for packages that have open exposures; refresh the `via` of every open exposure of that deployment on every scan (not just the scanned package). Same-ecosystem only, so names are enough; sort by name string.

## 3. History / `as_of`
Keep the current structures and ADD append-only histories (all appended inside the `apply_*` functions so journal replay rebuilds them; `dump()/load()` include them):
- `dep_attr_hist[dep] = [(day, criticality, windows)]` — first entry `(0, reset values)`; appended on each change.
- `dep_scan_hist[dep] = [(day, packages_tuple, last_scan_day)]` — appended on each scan; `packages_tuple` of shared interned `(eco, pkg, text)` tuples in output order. Initial: none (⇒ packages [] and last_scan_day null).
- Exposure EPISODES: `episodes[(dep, adv)] = [ {opened_day, closed_day|None, fix_by, states:[(day, version_text, via_tuple)]} ]`. The current open exposure is the last episode with `closed_day is None`; `exposures[dep][adv]` keeps pointing at that episode dict. Open ⇒ new episode (+ first state). Scan keeping it open ⇒ append `(day, text, via)` if text or via changed. Close ⇒ `closed_day = scan day`.
- Lookup at end of day t: attr/scan hist via `bisect_right(days, t) - 1` (last entry with day ≤ t; same-day entries ⇒ the last one). Episode visible iff `opened_day ≤ t and (closed_day is None or t < closed_day)` (so open+close the same day is invisible, reopen on the same day creates a separate visible episode); its state = last with state_day ≤ t.
- `as_of` view functions: `exposures_at(t)` iterating sorted keys `(dep, adv)` (maintain a sorted list of all keys ever opened; bisect for `after`; early stop at limit+1; filter team/deployment/ecosystem as today), `summary_at(t)`, `deployment_at(dep, t)`. Weight at t: `crit_at(dep,t) × severity × (10 if exploited_day is not None and exploited_day ≤ t) × (5 if t > fix_by)`. `exploited` flag = `exploited_day ≤ t`; `overdue` = `t > fix_by`.
- Parameter parsing: `as_of` text → `isascii() and isdigit()` → int; must be `floor ≤ t ≤ highest` (state field `floor`, 0 by default). Errors 422. Order in `/exposures`: 404 deployment → limit → after → ecosystem → as_of. `/summary` and `/deployments/{id}`: after 401/403/404, only as_of.
- Memory: intern `(eco,pkg,text)` tuples; histories grow only with scans/changes (scans are sent on change only).

## 4. Export / import
- `FORMAT_V3 = "exposure-state/3"` with histories, episodes, `floor`; accept `/1`, `/2`, `/3` (sha256 check on each doc's own state first).
- Migration `/2 → internal`: releases get `requires: []`; every open exposure becomes an episode `{opened_day, closed_day None, fix_by, states:[(opened_day, version, via=[pkg])]}`; `dep_attr_hist = [(0, current)]`, `dep_scan_hist = [(0, packages, last_scan_day)]` if scanned; `floor = doc.day`. `/1` first goes through the existing v1→v2 migration then the same. Stored idempotent responses are copied verbatim.
- Journal `import` record = `st.dump()` (v3) so restart restores floor and history.

## 5. Planner with joint closure sets
Terms: per deployment D (eligible: window today, not frozen), `running` map, `plan_assign[D]` = upgrades already chosen for D this plan (starts empty). A SET S = extra upgrades (pkg → (order, text)); the final per-D assignment is `plan_assign[D] ∪ S` and MUST satisfy `violations == []` (T11) with ≤1 upgrade per package and all versions released, non-yanked, strictly newer than running.
1. Candidate versions per package: ALL released non-yanked versions newer than running (≤ ~30). (Do NOT use only advisory-segment representatives: the right version may be an older member of a segment, e.g. libz 1.1.0 not 2.0.0.) Group by identical (listed-requirements fingerprint, advisory-cover set, which clients' ranges accept it) to prune equivalent versions.
2. Seeds: for each D, each package P with open exposures, each candidate v that closes ≥1 exposure of P (outside the advisory's ranges).
3. Completion (minimal valid set containing the seed): DFS / iterative deepening on |S|, bound |S| ≤ min(remaining slots_needed, 6). Start `assign = plan_assign[D] ∪ {P:v}`; while violations: take one violation (C requires B, range ρ); branch: (a) upgrade B (if run, not yet assigned) to any candidate version inside ρ; (b) upgrade C (if not yet assigned) to any candidate version whose release does not list B or lists B with a range containing B's final version; if neither option exists ⇒ dead branch. Memoise visited assignments; cap nodes per seed (e.g. 5000) and total time (~0.4 s); a requirement of an upgraded package on a package D does not run is unfixable (dead).
4. Slot cost of S given already-chosen groups: non-plain upgrades cost 1 per NEW (eco, pkg, version-order) group (0 when the group is already in the plan); each plain upgrade costs 1. A set is feasible iff cost ≤ remaining slots.
5. Value of S = Σ avoided exposure weight over the horizon (stage-1/2 score) for exposures closed by `plan_assign ∪ S` minus weight of exposures opened by the new versions (all upgraded packages, including completion packages). Pick greedily by value per new slot (ties: lower deployment_id, package), lazy re-evaluation after each pick (costs shrink as groups become shared; plan_assign[D] changes invalidate D's candidates). Continue while remaining slots > 0 and ANY feasible closing set exists (rule 4), including negative-value ones last. After slots hit 0, add free riders: closing members of already-taken groups whose set would cost 0 and stays valid.
6. Before responding, re-validate every deployment's final upgrade set with `violations()` and window/frozen/yank/newer checks; drop a set (and everything unsafe) if it fails — never emit an invalid plan.
7. Rule-4 test: brute force on small random worlds (≤4 packages, ≤4 versions, ≤3 deployments): for every plan with slots_taken < slots, enumerate all valid sets per deployment and assert none closes an exposure within the remaining slots.

## 6. Check order for new/changed endpoints
- `POST /releases`: 401 → 403 → body (incl. requires validation) 422 → key replay/reuse → stale_time → already_released.
- `GET /exposures`: 401 → 403 → deployment_id 404 → limit 422 → after 422 → ecosystem 422 → as_of 422 (as_of range depends on current highest day and floor).
- `GET /summary`: 401 → 403 → as_of 422. `GET /deployments/{id}`: 401 → 403 → path 404 (team: other's 404) → as_of 422.

## 7. Judgement calls / ambiguities (flag to Reviewer)
- `via` follows LISTED requirements (REQUIRES), not only holding ones; top-level likewise.
- A requirement naming a package the deployment does not run makes any upgrade set containing the requiring package invalid.
- `as_of` floor also applied to a stage-1 import. `as_of` accepts digit strings with leading zeros (same parser as `limit`).
