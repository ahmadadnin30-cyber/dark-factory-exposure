# Exposure stage 1 — requirement checklist

Section refs are to the stage-1 spec. Status maintained by Architect. Reviewer approved c7d1077 (harness stage 1 pass, isolated; clean docker build; 50-thread same-key probe; docker kill + restart replay).

## Rules and scope (§1)
- R01 (§1.1) What a deployment runs changes ONLY through a scan. Releases, advisories, changes, plans, exploit flags, tokens never alter it. — met (c7d1077)
- R02 (§1.2) Exposure holds iff deployment runs advisory.package at a version inside ANY of the advisory's ranges. — met (c7d1077)
- R03 (§1.3,§10) Plan upgrade only if: deployment's windows contain `day mod 7`; deployment runs the package; target is a RELEASED version strictly NEWER than the running one. — met (c7d1077)
- R04 (§1.3,§10) Plan has ≤ `slots` upgrades and ≤1 per (deployment, package). `slots` 0 → 201 with empty `upgrades`. — met (c7d1077)
- R05 (§1.4) Maximality: plan has < slots upgrades only if NO remaining allowed upgrade (R03 + not already planned for that dep/pkg) would close an open exposure. — met (c7d1077)
- R06 (§1.5,§9) `fix_by` is fixed when the exposure opens; never changes (not by criticality/window changes, exploit flag, scan that keeps it open at another in-range version). — met (c7d1077)
- R07 (§1,§2) Every operation correct under up to 50 concurrent requests and retries (all state transitions serialised; no lost update, no half-applied scan/import/reset). — met (c7d1077)

## Delivery / limits / durability (§2)
- R08 (§2) `Dockerfile` + `RUN.md` in stage-1/; one command builds and starts with no manual setup; honours `-e PORT=<port>`; needs no network at run time. — met (c7d1077)
- R09 (§2) `/health` 200 within 60 s of start. Per-request ≤1 s (≤10 s for `/_test/reset`, `/_test/import`) at max volume (20 teams, 300 deployments, 100 pkgs, 3000 releases, 600 advisories, 30 pkgs/deployment, 180 days). — met (c7d1077); Reviewer measured plan 0.22 s, export 0.29 s, import 0.81 s at full volume; CPU/memory caps not enforced in the probe
- R10 (§2) State survives container restart incl. `kill -9`: every response already sent (success OR recorded refusal) stays true; data on disk (use a data dir, declare VOLUME). Response is sent only AFTER its state change is fsynced. — met (c7d1077)

## Days, versions, names (§3)
- R11 (§3) Every state-changing request carries `day`: int ≥ 0 (bool, float, string, negative, missing → 422). — met (c7d1077)
- R12 (§3) `day` < highest accepted day → 409 `stale_time`, nothing changes. `day` == highest is fine. — met (c7d1077)
- R13 (§3) Highest accepted day rises only on a 200/201 response; refusals and idempotent replays never move it. Reset → 0. — met (c7d1077)
- R14 (§3) Window membership: `day mod 7 ∈ windows`. — met (c7d1077)
- R15 (§3) Version = `MAJOR.MINOR.PATCH`, 3 ints ≤9 digits each, no leading zero (`0` ok), nothing else (no spaces, no `+`, no trailing newline, no 4th part). Else 422. — met (c7d1077)
- R16 (§3) Versions compared numerically per component (1.10.0 > 1.9.0). — met (c7d1077)
- R17 (§3,§7) Range `{introduced, fixed}` each version|null, BOTH keys required, no others; inside iff (introduced null or v ≥ introduced) and (fixed null or v < fixed). Both versions and introduced ≥ fixed → 422. Both null allowed. — met (c7d1077)
- R18 (§3) package `^[a-z0-9][a-z0-9-]{0,63}$`; ids `^[A-Za-z0-9_.:-]{1,64}$` (use full-match, not `$`). Order of names/ids = plain string comparison. — met (c7d1077)

## Runtime contract (§4)
- R19 (§4) `GET /health` → 200 once ready (no auth). — met (c7d1077)
- R20 (§4) Error body `{"error":{"code","message"}}` with the status. Codes used: validation_failed, unauthenticated, forbidden, not_found, stale_time, already_released, already_exists, already_exploited, unknown_release, already_planned, token_taken, idempotency_key_reuse. — met (c7d1077)
- R21 (§4) 422 validation_failed: malformed JSON, non-object body, missing field, wrong type, out-of-range, unknown field in the body OR in a nested object (ranges, packages entries, reset teams/deployments entries). — met (c7d1077)
- R22 (§4) Unknown id in a path → 404 not_found. — met (c7d1077)
- R23 (§4) Check order, first failure wins: token (401) → caller allowed (403) → path ids (404) → body/headers incl. Idempotency-Key (422) → key repeat/reuse (§12) → stale_time (409) → state (409/404 e.g. unknown_release, already_*, unknown team in /tokens body). — met (c7d1077)
- R24 (§4) `POST /_test/reset` (no auth): body per §4 (teams[{team_id,token}], deployments[{deployment_id,team_id,criticality 1..5,windows non-empty distinct 0..6}], feed_token, scanner_token, ops_token; no extra fields; ids/tokens unique non-empty strings; tokens unique across all roles; every deployment.team_id listed) → 204. Replaces ALL state (releases, advisories, scans, plans, exposures, idempotency keys, held-token history); highest day 0. Invalid → 422, state untouched. — met (c7d1077)

## Callers (§5)
- R25 (§5) Every endpoint except `/health` and `/_test/*` needs `Authorization: Bearer <token>`; missing/unknown → 401. Known token not allowed → 403: feed = POST releases, advisories, exploited; scanner = POST scans; team = GET own deployments + exposures; ops = POST plans, changes, tokens + GET any deployment, exposures, advisory, summary. — met (c7d1077)
- R26 (§5) Team asking for another team's deployment (GET /deployments/{id}, GET /exposures?deployment_id=) → 404 not_found, never 403; team's exposure list contains only own deployments'. — met (c7d1077)
- R27 (§5) `POST /tokens` (ops): body = `token` (non-empty string), `day`, and exactly one target selector; anything else → 422. Success 200 `{"token":{<selector echoed>,"day":d}}`, never the token. Unknown team → 404 (state-stage). — met (c7d1077); caveat: garbled spec, body shape is Architect's reading
- R28 (§5) `token_taken` 409 if the token is held by ANY caller now OR EVER held one (rotated-away tokens, reset tokens, own current token). — met (c7d1077)
- R29 (§5) After rotation the old token → 401, new token acts as that caller; caller's idempotency keys unaffected. — met (c7d1077)

## Releases / advisories (§6, §7)
- R30 (§6) `POST /releases` {package,version,day} → 201 {"release":{package,version,day}}; same package+version → 409 already_released. A package exists once released. — met (c7d1077)
- R31 (§7) `POST /advisories` → 201 with `published_day`=day, `exploited_day` null; ranges 1..10 entries; severity int 0..100; likelihood int 0..1000; package need not be released; duplicate advisory_id → 409 already_exists. — met (c7d1077)
- R32 (§7,§9) Publishing an advisory opens exposures (opened_day = advisory's `day`) for every deployment already running the package in range. — met (c7d1077)
- R33 (§7) `POST /advisories/{id}/exploited` {day} → 200 advisory with exploited_day=day; already flagged → 409 already_exploited; unknown id → 404. `GET /advisories/{id}` (ops) → {"advisory":{…}}. — met (c7d1077)

## Deployments, scans, changes (§8)
- R34 (§8) `POST /deployments/{id}/scans` {day,packages:[{package,version}]}: list REPLACES what runs; empty list = nothing; duplicate package → 422; any package+version unreleased → 409 unknown_release with NO change. Sets last_scan_day=day. Response `{"deployment":{…}}`. — met (c7d1077)
- R35 (§8) `GET /deployments/{id}` returns deployment_id, team_id, criticality, windows, packages (sorted by package), last_scan_day (null before first scan). Team: own only; ops: any. — met (c7d1077)
- R36 (§8) `POST /deployments/{id}/changes` {day, criticality?, windows?} at least one of the two, each validated per §4; effective immediately (record, weights, later plans); does not move fix_by of open exposures. — met (c7d1077)

## Exposures (§9)
- R37 (§9) Exposure opens on the day rule 2 starts to hold (scan day or advisory publication day), closes when it stops holding; re-holding later = NEW exposure with new opened_day/fix_by. — met (c7d1077)
- R38 (§9) Scan that moves a deployment between two in-range versions keeps the SAME exposure (opened_day, fix_by unchanged) and `version` shows the version now run. — met (c7d1077)
- R39 (§9) Exposure JSON fields exactly: deployment_id, advisory_id, package, version, opened_day, fix_by, exploited, overdue. — met (c7d1077)
- R40 (§9) fix_by = opened_day + 7 (sev ≥90), +30 (70..89), +90 (40..69), +180 (<40). — met (c7d1077)
- R41 (§9) `exploited` true iff advisory has exploited_day (dynamic); `overdue` true iff highest accepted day > fix_by (dynamic). — met (c7d1077)
- R42 (§9) `GET /exposures` → {"exposures":[…],"has_more"}: open only, sorted by deployment_id then advisory_id; `deployment_id` filter; `limit` 1..500 default 100; `after`=`<dep>/<adv>` continues strictly after (target need not exist); has_more exact. Unknown deployment_id (or other team's, for a team) → 404; bad limit / malformed after (not exactly two valid ids joined by `/`) → 422; 404 checked before 422. Team sees own only. — met (c7d1077)

## Plans (§10)
- R43 (§10) `POST /plans` (ops) {day,slots 0..1000} → 201 {"plan":{day,slots,upgrades:[{deployment_id,package,version}]}}; second plan for a day (different key) → 409 already_planned (after stale check). A plan changes no running version (R01). Plan day raises highest day like any 201. — met (c7d1077)
- R44 (§10) An upgrade "closes an exposure" iff advisory's ranges don't contain the upgrade's version (R05 uses this). — met (c7d1077)

## Risk (§11)
- R45 (§11) weight(d) = criticality(d) × severity × (10 if exploited_day ≤ d else 1) × (5 if d > fix_by else 1), d = highest accepted day, criticality as currently stored. Exact integer arithmetic. — met (c7d1077)
- R46 (§11) `GET /summary` (ops) → {day,open_exposures,overdue,exploited_open,risk}; day = highest accepted day. — met (c7d1077)

## Retries (§12)
- R47 (§12) Idempotency-Key header (1..200 chars) required on POST releases, advisories, exploited, scans, changes, tokens, plans; missing/empty/too long → 422. — met (c7d1077)
- R48 (§12) Keys scoped to the CALLER (feed / scanner / ops), not the token. Same key + same path + same body → first response replayed (status+body), no state change; includes first-response refusals (stale_time, already_*, unknown_release, 404 unknown team…). Same key + different body or different path → 409 idempotency_key_reuse. — met (c7d1077)
- R49 (§12) Replay is recognised before stale_time and after body validation; replays survive restart and export/import. Only responses produced at/after the key stage are recorded (401/403/path-404/422 are not). — met (c7d1077)

## State transfer (§13)
- R50 (§13) `GET /_test/export` → JSON; `POST /_test/import` → 204; restores teams, deployments (current values), current + held tokens, releases, advisories (incl. exploited), scans, changes, open exposures (opened_day), plans, highest day, idempotency records. Behaviour after import is identical to the exporter. — met (c7d1077)
- R51 (§13) Import of a document the service didn't produce (wrong shape, wrong marker/checksum, inconsistent refs) → 422, nothing changed. Import durable across restart too. — met (c7d1077)

## Quality (§11, §14 — not a requirement, drives score)
- Q1 Plans should beat §14 on quarter loss (see DESIGN.md §Planner). Must never break R03–R05. — implemented; loss vs §14 NOT measured by Reviewer (known gap, Engineer's comparison runs pending)
