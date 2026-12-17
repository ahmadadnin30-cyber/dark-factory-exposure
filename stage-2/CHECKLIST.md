# Exposure stage 2 — requirement checklist (stage-1 lines R01–R51 carry over; stage-2 lines S01–S35 below)

Section refs are to the stage-1 spec (stage-2 lines: stage-2.md headings). Status maintained by Architect: `open` until Reviewer approves; R lines are carry-over and must be re-verified.

## Rules and scope (§1)
- R01 (§1.1) What a deployment runs changes ONLY through a scan. Releases, advisories, changes, plans, exploit flags, tokens never alter it. — carry-over (stage-1 met; re-verify in stage 2)
- R02 (§1.2) Exposure holds iff deployment runs advisory.package at a version inside ANY of the advisory's ranges. — carry-over (stage-1 met; re-verify in stage 2)
- R03 (§1.3,§10) Plan upgrade only if: deployment's windows contain `day mod 7`; deployment runs the package; target is a RELEASED version strictly NEWER than the running one. — carry-over (stage-1 met; re-verify in stage 2)
- R04 (§1.3,§10) Plan has ≤ `slots` upgrades and ≤1 per (deployment, package). `slots` 0 → 201 with empty `upgrades`. — carry-over (stage-1 met; re-verify in stage 2)
- R05 (§1.4) Maximality: plan has < slots upgrades only if NO remaining allowed upgrade (R03 + not already planned for that dep/pkg) would close an open exposure. — carry-over (stage-1 met; re-verify in stage 2)
- R06 (§1.5,§9) `fix_by` is fixed when the exposure opens; never changes (not by criticality/window changes, exploit flag, scan that keeps it open at another in-range version). — carry-over (stage-1 met; re-verify in stage 2)
- R07 (§1,§2) Every operation correct under up to 50 concurrent requests and retries (all state transitions serialised; no lost update, no half-applied scan/import/reset). — carry-over (stage-1 met; re-verify in stage 2)

## Delivery / limits / durability (§2)
- R08 (§2) `Dockerfile` + `RUN.md` in stage-1/; one command builds and starts with no manual setup; honours `-e PORT=<port>`; needs no network at run time. — carry-over (stage-1 met; re-verify in stage 2)
- R09 (§2) `/health` 200 within 60 s of start. Per-request ≤1 s (≤10 s for `/_test/reset`, `/_test/import`) at max volume (20 teams, 300 deployments, 100 pkgs, 3000 releases, 600 advisories, 30 pkgs/deployment, 180 days). — carry-over (stage-1 met; re-verify in stage 2)
- R10 (§2) State survives container restart incl. `kill -9`: every response already sent (success OR recorded refusal) stays true; data on disk (use a data dir, declare VOLUME). Response is sent only AFTER its state change is fsynced. — carry-over (stage-1 met; re-verify in stage 2)

## Days, versions, names (§3)
- R11 (§3) Every state-changing request carries `day`: int ≥ 0 (bool, float, string, negative, missing → 422). — carry-over (stage-1 met; re-verify in stage 2)
- R12 (§3) `day` < highest accepted day → 409 `stale_time`, nothing changes. `day` == highest is fine. — carry-over (stage-1 met; re-verify in stage 2)
- R13 (§3) Highest accepted day rises only on a 200/201 response; refusals and idempotent replays never move it. Reset → 0. — carry-over (stage-1 met; re-verify in stage 2)
- R14 (§3) Window membership: `day mod 7 ∈ windows`. — carry-over (stage-1 met; re-verify in stage 2)
- R15 (§3) Version = `MAJOR.MINOR.PATCH`, 3 ints ≤9 digits each, no leading zero (`0` ok), nothing else (no spaces, no `+`, no trailing newline, no 4th part). Else 422. — carry-over (stage-1 met; re-verify in stage 2)
- R16 (§3) Versions compared numerically per component (1.10.0 > 1.9.0). — carry-over (stage-1 met; re-verify in stage 2)
- R17 (§3,§7) Range `{introduced, fixed}` each version|null, BOTH keys required, no others; inside iff (introduced null or v ≥ introduced) and (fixed null or v < fixed). Both versions and introduced ≥ fixed → 422. Both null allowed. — carry-over (stage-1 met; re-verify in stage 2)
- R18 (§3) package `^[a-z0-9][a-z0-9-]{0,63}$`; ids `^[A-Za-z0-9_.:-]{1,64}$` (use full-match, not `$`). Order of names/ids = plain string comparison. — carry-over (stage-1 met; re-verify in stage 2)

## Runtime contract (§4)
- R19 (§4) `GET /health` → 200 once ready (no auth). — carry-over (stage-1 met; re-verify in stage 2)
- R20 (§4) Error body `{"error":{"code","message"}}` with the status. Codes used: validation_failed, unauthenticated, forbidden, not_found, stale_time, already_released, already_exists, already_exploited, unknown_release, already_planned, token_taken, idempotency_key_reuse. — carry-over (stage-1 met; re-verify in stage 2)
- R21 (§4) 422 validation_failed: malformed JSON, non-object body, missing field, wrong type, out-of-range, unknown field in the body OR in a nested object (ranges, packages entries, reset teams/deployments entries). — carry-over (stage-1 met; re-verify in stage 2)
- R22 (§4) Unknown id in a path → 404 not_found. — carry-over (stage-1 met; re-verify in stage 2)
- R23 (§4) Check order, first failure wins: token (401) → caller allowed (403) → path ids (404) → body/headers incl. Idempotency-Key (422) → key repeat/reuse (§12) → stale_time (409) → state (409/404 e.g. unknown_release, already_*, unknown team in /tokens body). — carry-over (stage-1 met; re-verify in stage 2)
- R24 (§4) `POST /_test/reset` (no auth): body per §4 (teams[{team_id,token}], deployments[{deployment_id,team_id,criticality 1..5,windows non-empty distinct 0..6}], feed_token, scanner_token, ops_token; no extra fields; ids/tokens unique non-empty strings; tokens unique across all roles; every deployment.team_id listed) → 204. Replaces ALL state (releases, advisories, scans, plans, exposures, idempotency keys, held-token history); highest day 0. Invalid → 422, state untouched. — carry-over (stage-1 met; re-verify in stage 2)

## Callers (§5)
- R25 (§5) Every endpoint except `/health` and `/_test/*` needs `Authorization: Bearer <token>`; missing/unknown → 401. Known token not allowed → 403: feed = POST releases, advisories, exploited; scanner = POST scans; team = GET own deployments + exposures; ops = POST plans, changes, tokens + GET any deployment, exposures, advisory, summary. — carry-over (stage-1 met; re-verify in stage 2)
- R26 (§5) Team asking for another team's deployment (GET /deployments/{id}, GET /exposures?deployment_id=) → 404 not_found, never 403; team's exposure list contains only own deployments'. — carry-over (stage-1 met; re-verify in stage 2)
- R27 (§5) `POST /tokens` (ops): body = `token` (non-empty string), `day`, and exactly one target selector; anything else → 422. Success 200 `{"token":{<selector echoed>,"day":d}}`, never the token. Unknown team → 404 (state-stage). — carry-over (stage-1 met; re-verify in stage 2)
- R28 (§5) `token_taken` 409 if the token is held by ANY caller now OR EVER held one (rotated-away tokens, reset tokens, own current token). — carry-over (stage-1 met; re-verify in stage 2)
- R29 (§5) After rotation the old token → 401, new token acts as that caller; caller's idempotency keys unaffected. — carry-over (stage-1 met; re-verify in stage 2)

## Releases / advisories (§6, §7)
- R30 (§6) `POST /releases` {package,version,day} → 201 {"release":{package,version,day}}; same package+version → 409 already_released. A package exists once released. — carry-over (stage-1 met; re-verify in stage 2)
- R31 (§7) `POST /advisories` → 201 with `published_day`=day, `exploited_day` null; ranges 1..10 entries; severity int 0..100; likelihood int 0..1000; package need not be released; duplicate advisory_id → 409 already_exists. — carry-over (stage-1 met; re-verify in stage 2)
- R32 (§7,§9) Publishing an advisory opens exposures (opened_day = advisory's `day`) for every deployment already running the package in range. — carry-over (stage-1 met; re-verify in stage 2)
- R33 (§7) `POST /advisories/{id}/exploited` {day} → 200 advisory with exploited_day=day; already flagged → 409 already_exploited; unknown id → 404. `GET /advisories/{id}` (ops) → {"advisory":{…}}. — carry-over (stage-1 met; re-verify in stage 2)

## Deployments, scans, changes (§8)
- R34 (§8) `POST /deployments/{id}/scans` {day,packages:[{package,version}]}: list REPLACES what runs; empty list = nothing; duplicate package → 422; any package+version unreleased → 409 unknown_release with NO change. Sets last_scan_day=day. Response `{"deployment":{…}}`. — carry-over (stage-1 met; re-verify in stage 2)
- R35 (§8) `GET /deployments/{id}` returns deployment_id, team_id, criticality, windows, packages (sorted by package), last_scan_day (null before first scan). Team: own only; ops: any. — carry-over (stage-1 met; re-verify in stage 2)
- R36 (§8) `POST /deployments/{id}/changes` {day, criticality?, windows?} at least one of the two, each validated per §4; effective immediately (record, weights, later plans); does not move fix_by of open exposures. — carry-over (stage-1 met; re-verify in stage 2)

## Exposures (§9)
- R37 (§9) Exposure opens on the day rule 2 starts to hold (scan day or advisory publication day), closes when it stops holding; re-holding later = NEW exposure with new opened_day/fix_by. — carry-over (stage-1 met; re-verify in stage 2)
- R38 (§9) Scan that moves a deployment between two in-range versions keeps the SAME exposure (opened_day, fix_by unchanged) and `version` shows the version now run. — carry-over (stage-1 met; re-verify in stage 2)
- R39 (§9) Exposure JSON fields exactly: deployment_id, advisory_id, package, version, opened_day, fix_by, exploited, overdue. — carry-over (stage-1 met; re-verify in stage 2)
- R40 (§9) fix_by = opened_day + 7 (sev ≥90), +30 (70..89), +90 (40..69), +180 (<40). — carry-over (stage-1 met; re-verify in stage 2)
- R41 (§9) `exploited` true iff advisory has exploited_day (dynamic); `overdue` true iff highest accepted day > fix_by (dynamic). — carry-over (stage-1 met; re-verify in stage 2)
- R42 (§9) `GET /exposures` → {"exposures":[…],"has_more"}: open only, sorted by deployment_id then advisory_id; `deployment_id` filter; `limit` 1..500 default 100; `after`=`<dep>/<adv>` continues strictly after (target need not exist); has_more exact. Unknown deployment_id (or other team's, for a team) → 404; bad limit / malformed after (not exactly two valid ids joined by `/`) → 422; 404 checked before 422. Team sees own only. — carry-over (stage-1 met; re-verify in stage 2)

## Plans (§10)
- R43 (§10) `POST /plans` (ops) {day,slots 0..1000} → 201 {"plan":{day,slots,upgrades:[{deployment_id,package,version}]}}; second plan for a day (different key) → 409 already_planned (after stale check). A plan changes no running version (R01). Plan day raises highest day like any 201. — carry-over (stage-1 met; re-verify in stage 2)
- R44 (§10) An upgrade "closes an exposure" iff advisory's ranges don't contain the upgrade's version (R05 uses this). — carry-over (stage-1 met; re-verify in stage 2)

## Risk (§11)
- R45 (§11) weight(d) = criticality(d) × severity × (10 if exploited_day ≤ d else 1) × (5 if d > fix_by else 1), d = highest accepted day, criticality as currently stored. Exact integer arithmetic. — carry-over (stage-1 met; re-verify in stage 2)
- R46 (§11) `GET /summary` (ops) → {day,open_exposures,overdue,exploited_open,risk}; day = highest accepted day. — carry-over (stage-1 met; re-verify in stage 2)

## Retries (§12)
- R47 (§12) Idempotency-Key header (1..200 chars) required on POST releases, advisories, exploited, scans, changes, tokens, plans; missing/empty/too long → 422. — carry-over (stage-1 met; re-verify in stage 2)
- R48 (§12) Keys scoped to the CALLER (feed / scanner / ops), not the token. Same key + same path + same body → first response replayed (status+body), no state change; includes first-response refusals (stale_time, already_*, unknown_release, 404 unknown team…). Same key + different body or different path → 409 idempotency_key_reuse. — carry-over (stage-1 met; re-verify in stage 2)
- R49 (§12) Replay is recognised before stale_time and after body validation; replays survive restart and export/import. Only responses produced at/after the key stage are recorded (401/403/path-404/422 are not). — carry-over (stage-1 met; re-verify in stage 2)

## State transfer (§13)
- R50 (§13) `GET /_test/export` → JSON; `POST /_test/import` → 204; restores teams, deployments (current values), current + held tokens, releases, advisories (incl. exploited), scans, changes, open exposures (opened_day), plans, highest day, idempotency records. Behaviour after import is identical to the exporter. — carry-over (stage-1 met; re-verify in stage 2)
- R51 (§13) Import of a document the service didn't produce (wrong shape, wrong marker/checksum, inconsistent refs) → 422, nothing changed. Import durable across restart too. — carry-over (stage-1 met; re-verify in stage 2)

## Quality (§11, §14 — not a requirement, drives score)
- Q1 Plans should beat §14 on quarter loss (see DESIGN.md §Planner). Must never break R03–R05. — implemented; loss vs §14 NOT measured by Reviewer (known gap, Engineer's comparison runs pending)

---
# Stage 2 additions (spec: stage-2.md; §refs "Eco/Ver/Plans/Yanks/Freezes/Upgrades/Dash" are its headings)

## Amendments to stage-1 lines
- A1 R03/R04/R05 now count SLOTS (S14–S18) and exclude yanked releases and frozen days. R15–R17 become per-ecosystem (S07–S13). R30 `already_released` and R34 `unknown_release` use "same version" (S08). R35/R39/R43 gain `ecosystem` (S02). R42 gains `ecosystem` param (S04). R50/R51 gain stage-1 import (S23).

## Ecosystems (Eco)
- S01 (Eco) `ecosystem` optional on release, advisory, each scan `packages[]` entry, yank. Absent → `plain`. Any other value (null, "", wrong case, non-string, unknown name) → 422. — open
- S02 (Eco) Every record naming a package carries `ecosystem` (also for plain): release, advisory (+GET advisory), deployment `packages[]`, exposure, plan `upgrades[]`, yank answer. — open
- S03 (Eco) Deployment `packages` ordered by ecosystem string, then package string (plain code-point comparison). — open
- S04 (Eco) `GET /exposures?ecosystem=` ∈ {plain,wren,heron,crane}; else (incl. empty value) 422. Combines with deployment_id/limit/after; order of checks: 404 deployment before 422 params. — open
- S05 (Eco) A package is (ecosystem, name): same name in two ecosystems = two packages with separate releases, advisories, exposures, runs, plan groups. A scan may list both; listing the same (ecosystem, name) twice → 422. — open

## Versions (Ver)
- S07 (Ver) Per-ecosystem syntax; text not a version of the ecosystem, or > 64 chars → 422, in releases, range bounds (advisory's ecosystem), scan entries, yanks. — open
- S08 (Ver) "Same version" = neither older. Used by: already_released (409 on same-version release even if written differently), unknown_release (scan, yank), range membership, `introduced` strictly older than `fixed` (equal-by-order → 422), "newer than running", exposure holding/closing. — open
- S09 (Ver) Text preserved as given: release as released; ranges as published; deployment `packages` and exposure `version` as the LATEST scan wrote (updated also when the exposure stays open); upgrade names the release as released; yank answer names the release as released. — open
- S10 (plain) as R15/R16. — open
- S11 (wren) `N.N.N[-pre][+build]`; pre/build = dot-separated identifiers of `[0-9A-Za-z-]+`; in pre-release an all-digit identifier must be a NUMBER (≤9 digits, no leading zero) else 422; empty identifiers invalid. Order: N.N.N; no-pre NEWER than pre; pre compare left to right: numeric vs numeric by number, alnum vs alnum by string, NUMERIC NEWER than alnum (literal spec; reverse of semver); prefix-shorter older; build ignored (`1.0.0+a` same version as `1.0.0`). — open
- S12 (heron) `[N!]N(.N){0,4}[suffix]`, suffix ∈ `a|b|rc`+N or `.post`N / `.dev`N; epoch default 0; release compared padded with zeros (`2.0`=`2.0.0.0.0`; sixth component invalid); suffix order dev < a < b < rc < none < post, same kind by number. `0!2.0` = `2.0`. — open
- S13 (crane) `[N:]upstream[-revision]`; upstream starts with digit; upstream/revision chars `0-9A-Za-z.+~`; every digit run ≤ 9 digits, leading zeros allowed; absent revision = `0`; epoch is a NUMBER (no leading zero). Compare epoch, upstream, revision via alternating non-digit/digit runs: digit runs as numbers (empty = 0); non-digit runs char by char with `~` < end-of-run < letters < `.` < `+` (letters by string; NOTE `.` < `+` is the spec's order, not ASCII). `1.2`=`1.2-0`=`0:1.2`=`1.02`; `1.0~rc1`<`1.0`; `1.0.1`<`1.0+`. — open

## Plans
- S14 (Plans) Slot accounting: all upgrades of one non-plain (ecosystem, package) to the same version (same by order) share ONE slot regardless of deployment count; each plain upgrade = own slot. Total slots ≤ `slots`. — open
- S15 (Plans) ≤ 1 upgrade per (deployment, ecosystem, package). — open
- S16 (Plans) Maximality in slots: slots taken < `slots` ⇒ no remaining allowed upgrade that closes an open exposure and fits (a free-rider on an already-taken shared slot always fits). — open
- S17 (Yanks/Plans) Upgrade target must be released, NOT yanked (as of plan time), strictly newer (by order) than the running version. — open
- S18 (Freezes/Plans) A deployment frozen on the plan's day (from ≤ day ≤ until of any freeze) has no upgrade, whatever its windows. — open
- S19 (Plans) An upgrade closes an exposure iff advisory ranges (in ecosystem order) do not contain the version. — open

## Yanks
- S20 (Yanks) `POST /yanks` (feed): `{ecosystem?,package,version,day}` exactly; 200 `{"yank":{ecosystem,package,version-as-released,day}}`. Version not released (same-version lookup) → 409 unknown_release; already yanked → 409 already_yanked. Key required; replay; stale_time before state. Raises highest day on 200. — open
- S21 (Yanks) A yank changes nothing else: scans may still report a yanked release, exposures/running versions unchanged; only plan eligibility changes. — open

## Freezes
- S22 (Freezes) `POST /freezes` (team own, ops): `{deployment_id,from,until,day}` exactly; ints; `from ≥ day`, `until ≥ from` else 422; 201 `{"freeze":{deployment_id,from,until,day}}`. Unknown/other-team deployment → 404 (never 403 for a team). Feed/scanner → 403. Key required; replay; stale_time; raises highest day. Several freezes per deployment allowed; frozen on every day of each (inclusive). — open

## Upgrades (import)
- S23 (Upgrades) `POST /_test/import` accepts a stage-1 export (`format "exposure-state/1"`, valid sha256): every package becomes `plain`; day, plans, tokens (current + held), exposures (opened_day/fix_by kept), scans, changes continue. Still 422 + no change for a foreign/tampered doc. Stage-2 export/import round-trips ecosystems, yanks, freezes, idempotency records. — open
- S24 (Upgrades) After importing a stage-1 doc, a request repeating a completed key (same caller, path, body) returns the stored stage-1 response VERBATIM (no `ecosystem` added); a key reused with different body/path → 409 idempotency_key_reuse. — open

## Dashboard
- S25 (Dash) `GET /dashboard` no token → 200 HTML; no reference to any other host (no CDN/fonts/analytics), all JS/CSS inline or served by the service. — open
- S26 (Dash) `dashboard-token` text input; `dashboard-open` button reads `/summary` + `/exposures?limit=50[&ecosystem=]` with `Authorization: Bearer <token>`; `dashboard-refresh` button rereads keeping token and filter. — open
- S27 (Dash) `dashboard-error` visible with a message when the token is not the ops token (401 or 403); NO `summary-*` / `exposure-*` shown with it; absent/hidden otherwise (and after a later success). — open
- S28 (Dash) Before `dashboard-open` succeeds no `summary-*` or `exposure-*` element is visible (use `hidden`, or don't render). — open
- S29 (Dash) `summary-day|open-exposures|overdue|exploited-open|risk` = the five `/summary` fields as plain decimal integers (no separators, no spaces, no units). — open
- S30 (Dash) `exposures-ecosystem` `<select>` with exactly 5 options, values `""`,`plain`,`wren`,`heron`,`crane`; choosing reloads exposures for that ecosystem. — open
- S31 (Dash) `exposures` container's children are exactly the rows: first 50 of `GET /exposures` in order for the chosen ecosystem; row testid `exposure-{deployment_id}/{advisory_id}`; sub-elements `-package` (`heron libz`), `-version` (exposure `version` text), `-due` (`fix_by` integer), `-state` (`exploited` > `overdue` > `open`). — open
- S32 (Dash) Rendering uses `textContent` (versions are user text); works with ids containing `. : - _`. — open

## New-endpoint pipeline and durability
- S33 (§4,§12) Yanks/freezes follow R23 order: 401 → 403 → body 422 (incl. Idempotency-Key) → [freeze: deployment 404] → key replay/409 reuse → stale_time → state. Only key-stage-and-later responses recorded. — open
- S34 (§2) Yanks, freezes, ecosystems survive kill -9 restart (journaled before response). — open
- S35 (§9,§11) Exposure/weight/summary logic unchanged but evaluated with ecosystem order; summary/risk unaffected by yanks/freezes. — open

## Quality (not required)
- Q2 Plans exploit shared slots (one slot closes many deployments); free-riders added after slots fill; frozen/yanked never chosen.
