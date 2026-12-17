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
