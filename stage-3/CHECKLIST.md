# Exposure stage 3 — requirement checklist (R01–R51 and S01–S35 carry over; new lines T01–T24 at the end)

Status maintained by Architect: `open` until Reviewer approves; carry-over lines must be re-verified in stage 3. Section refs: §N = stage-1.md, named sections = stage-2.md, T lines = stage-3.md.

## Rules and scope (§1)
- R01 (§1.1) What a deployment runs changes ONLY through a scan. Releases, advisories, changes, plans, exploit flags, tokens never alter it. — carry-over (re-verify in stage 3)
- R02 (§1.2) Exposure holds iff deployment runs advisory.package at a version inside ANY of the advisory's ranges. — carry-over (re-verify in stage 3)
- R03 (§1.3,§10) Plan upgrade only if: deployment's windows contain `day mod 7`; deployment runs the package; target is a RELEASED version strictly NEWER than the running one. — carry-over (re-verify in stage 3)
- R04 (§1.3,§10) Plan has ≤ `slots` upgrades and ≤1 per (deployment, package). `slots` 0 → 201 with empty `upgrades`. — carry-over (re-verify in stage 3)
- R05 (§1.4) Maximality: plan has < slots upgrades only if NO remaining allowed upgrade (R03 + not already planned for that dep/pkg) would close an open exposure. — carry-over (re-verify in stage 3)
- R06 (§1.5,§9) `fix_by` is fixed when the exposure opens; never changes (not by criticality/window changes, exploit flag, scan that keeps it open at another in-range version). — carry-over (re-verify in stage 3)
- R07 (§1,§2) Every operation correct under up to 50 concurrent requests and retries (all state transitions serialised; no lost update, no half-applied scan/import/reset). — carry-over (re-verify in stage 3)

## Delivery / limits / durability (§2)
- R08 (§2) `Dockerfile` + `RUN.md` in stage-1/; one command builds and starts with no manual setup; honours `-e PORT=<port>`; needs no network at run time. — carry-over (re-verify in stage 3)
- R09 (§2) `/health` 200 within 60 s of start. Per-request ≤1 s (≤10 s for `/_test/reset`, `/_test/import`) at max volume (20 teams, 300 deployments, 100 pkgs, 3000 releases, 600 advisories, 30 pkgs/deployment, 180 days). — carry-over (re-verify in stage 3)
- R10 (§2) State survives container restart incl. `kill -9`: every response already sent (success OR recorded refusal) stays true; data on disk (use a data dir, declare VOLUME). Response is sent only AFTER its state change is fsynced. — carry-over (re-verify in stage 3)

## Days, versions, names (§3)
- R11 (§3) Every state-changing request carries `day`: int ≥ 0 (bool, float, string, negative, missing → 422). — carry-over (re-verify in stage 3)
- R12 (§3) `day` < highest accepted day → 409 `stale_time`, nothing changes. `day` == highest is fine. — carry-over (re-verify in stage 3)
- R13 (§3) Highest accepted day rises only on a 200/201 response; refusals and idempotent replays never move it. Reset → 0. — carry-over (re-verify in stage 3)
- R14 (§3) Window membership: `day mod 7 ∈ windows`. — carry-over (re-verify in stage 3)
- R15 (§3) Version = `MAJOR.MINOR.PATCH`, 3 ints ≤9 digits each, no leading zero (`0` ok), nothing else (no spaces, no `+`, no trailing newline, no 4th part). Else 422. — carry-over (re-verify in stage 3)
- R16 (§3) Versions compared numerically per component (1.10.0 > 1.9.0). — carry-over (re-verify in stage 3)
- R17 (§3,§7) Range `{introduced, fixed}` each version|null, BOTH keys required, no others; inside iff (introduced null or v ≥ introduced) and (fixed null or v < fixed). Both versions and introduced ≥ fixed → 422. Both null allowed. — carry-over (re-verify in stage 3)
- R18 (§3) package `^[a-z0-9][a-z0-9-]{0,63}$`; ids `^[A-Za-z0-9_.:-]{1,64}$` (use full-match, not `$`). Order of names/ids = plain string comparison. — carry-over (re-verify in stage 3)

## Runtime contract (§4)
- R19 (§4) `GET /health` → 200 once ready (no auth). — carry-over (re-verify in stage 3)
- R20 (§4) Error body `{"error":{"code","message"}}` with the status. Codes used: validation_failed, unauthenticated, forbidden, not_found, stale_time, already_released, already_exists, already_exploited, unknown_release, already_planned, token_taken, idempotency_key_reuse. — carry-over (re-verify in stage 3)
- R21 (§4) 422 validation_failed: malformed JSON, non-object body, missing field, wrong type, out-of-range, unknown field in the body OR in a nested object (ranges, packages entries, reset teams/deployments entries). — carry-over (re-verify in stage 3)
- R22 (§4) Unknown id in a path → 404 not_found. — carry-over (re-verify in stage 3)
- R23 (§4) Check order, first failure wins: token (401) → caller allowed (403) → path ids (404) → body/headers incl. Idempotency-Key (422) → key repeat/reuse (§12) → stale_time (409) → state (409/404 e.g. unknown_release, already_*, unknown team in /tokens body). — carry-over (re-verify in stage 3)
- R24 (§4) `POST /_test/reset` (no auth): body per §4 (teams[{team_id,token}], deployments[{deployment_id,team_id,criticality 1..5,windows non-empty distinct 0..6}], feed_token, scanner_token, ops_token; no extra fields; ids/tokens unique non-empty strings; tokens unique across all roles; every deployment.team_id listed) → 204. Replaces ALL state (releases, advisories, scans, plans, exposures, idempotency keys, held-token history); highest day 0. Invalid → 422, state untouched. — carry-over (re-verify in stage 3)

## Callers (§5)
- R25 (§5) Every endpoint except `/health` and `/_test/*` needs `Authorization: Bearer <token>`; missing/unknown → 401. Known token not allowed → 403: feed = POST releases, advisories, exploited; scanner = POST scans; team = GET own deployments + exposures; ops = POST plans, changes, tokens + GET any deployment, exposures, advisory, summary. — carry-over (re-verify in stage 3)
- R26 (§5) Team asking for another team's deployment (GET /deployments/{id}, GET /exposures?deployment_id=) → 404 not_found, never 403; team's exposure list contains only own deployments'. — carry-over (re-verify in stage 3)
- R27 (§5) `POST /tokens` (ops): body = `token` (non-empty string), `day`, and exactly one target selector; anything else → 422. Success 200 `{"token":{<selector echoed>,"day":d}}`, never the token. Unknown team → 404 (state-stage). — carry-over (re-verify in stage 3)
- R28 (§5) `token_taken` 409 if the token is held by ANY caller now OR EVER held one (rotated-away tokens, reset tokens, own current token). — carry-over (re-verify in stage 3)
- R29 (§5) After rotation the old token → 401, new token acts as that caller; caller's idempotency keys unaffected. — carry-over (re-verify in stage 3)

## Releases / advisories (§6, §7)
- R30 (§6) `POST /releases` {package,version,day} → 201 {"release":{package,version,day}}; same package+version → 409 already_released. A package exists once released. — carry-over (re-verify in stage 3)
- R31 (§7) `POST /advisories` → 201 with `published_day`=day, `exploited_day` null; ranges 1..10 entries; severity int 0..100; likelihood int 0..1000; package need not be released; duplicate advisory_id → 409 already_exists. — carry-over (re-verify in stage 3)
- R32 (§7,§9) Publishing an advisory opens exposures (opened_day = advisory's `day`) for every deployment already running the package in range. — carry-over (re-verify in stage 3)
- R33 (§7) `POST /advisories/{id}/exploited` {day} → 200 advisory with exploited_day=day; already flagged → 409 already_exploited; unknown id → 404. `GET /advisories/{id}` (ops) → {"advisory":{…}}. — carry-over (re-verify in stage 3)

## Deployments, scans, changes (§8)
- R34 (§8) `POST /deployments/{id}/scans` {day,packages:[{package,version}]}: list REPLACES what runs; empty list = nothing; duplicate package → 422; any package+version unreleased → 409 unknown_release with NO change. Sets last_scan_day=day. Response `{"deployment":{…}}`. — carry-over (re-verify in stage 3)
- R35 (§8) `GET /deployments/{id}` returns deployment_id, team_id, criticality, windows, packages (sorted by package), last_scan_day (null before first scan). Team: own only; ops: any. — carry-over (re-verify in stage 3)
- R36 (§8) `POST /deployments/{id}/changes` {day, criticality?, windows?} at least one of the two, each validated per §4; effective immediately (record, weights, later plans); does not move fix_by of open exposures. — carry-over (re-verify in stage 3)

## Exposures (§9)
- R37 (§9) Exposure opens on the day rule 2 starts to hold (scan day or advisory publication day), closes when it stops holding; re-holding later = NEW exposure with new opened_day/fix_by. — carry-over (re-verify in stage 3)
- R38 (§9) Scan that moves a deployment between two in-range versions keeps the SAME exposure (opened_day, fix_by unchanged) and `version` shows the version now run. — carry-over (re-verify in stage 3)
- R39 (§9) Exposure JSON fields exactly: deployment_id, advisory_id, package, version, opened_day, fix_by, exploited, overdue. — carry-over (re-verify in stage 3)
- R40 (§9) fix_by = opened_day + 7 (sev ≥90), +30 (70..89), +90 (40..69), +180 (<40). — carry-over (re-verify in stage 3)
- R41 (§9) `exploited` true iff advisory has exploited_day (dynamic); `overdue` true iff highest accepted day > fix_by (dynamic). — carry-over (re-verify in stage 3)
- R42 (§9) `GET /exposures` → {"exposures":[…],"has_more"}: open only, sorted by deployment_id then advisory_id; `deployment_id` filter; `limit` 1..500 default 100; `after`=`<dep>/<adv>` continues strictly after (target need not exist); has_more exact. Unknown deployment_id (or other team's, for a team) → 404; bad limit / malformed after (not exactly two valid ids joined by `/`) → 422; 404 checked before 422. Team sees own only. — carry-over (re-verify in stage 3)

## Plans (§10)
- R43 (§10) `POST /plans` (ops) {day,slots 0..1000} → 201 {"plan":{day,slots,upgrades:[{deployment_id,package,version}]}}; second plan for a day (different key) → 409 already_planned (after stale check). A plan changes no running version (R01). Plan day raises highest day like any 201. — carry-over (re-verify in stage 3)
- R44 (§10) An upgrade "closes an exposure" iff advisory's ranges don't contain the upgrade's version (R05 uses this). — carry-over (re-verify in stage 3)

## Risk (§11)
- R45 (§11) weight(d) = criticality(d) × severity × (10 if exploited_day ≤ d else 1) × (5 if d > fix_by else 1), d = highest accepted day, criticality as currently stored. Exact integer arithmetic. — carry-over (re-verify in stage 3)
- R46 (§11) `GET /summary` (ops) → {day,open_exposures,overdue,exploited_open,risk}; day = highest accepted day. — carry-over (re-verify in stage 3)

## Retries (§12)
- R47 (§12) Idempotency-Key header (1..200 chars) required on POST releases, advisories, exploited, scans, changes, tokens, plans; missing/empty/too long → 422. — carry-over (re-verify in stage 3)
- R48 (§12) Keys scoped to the CALLER (feed / scanner / ops), not the token. Same key + same path + same body → first response replayed (status+body), no state change; includes first-response refusals (stale_time, already_*, unknown_release, 404 unknown team…). Same key + different body or different path → 409 idempotency_key_reuse. — carry-over (re-verify in stage 3)
- R49 (§12) Replay is recognised before stale_time and after body validation; replays survive restart and export/import. Only responses produced at/after the key stage are recorded (401/403/path-404/422 are not). — carry-over (re-verify in stage 3)

## State transfer (§13)
- R50 (§13) `GET /_test/export` → JSON; `POST /_test/import` → 204; restores teams, deployments (current values), current + held tokens, releases, advisories (incl. exploited), scans, changes, open exposures (opened_day), plans, highest day, idempotency records. Behaviour after import is identical to the exporter. — carry-over (re-verify in stage 3)
- R51 (§13) Import of a document the service didn't produce (wrong shape, wrong marker/checksum, inconsistent refs) → 422, nothing changed. Import durable across restart too. — carry-over (re-verify in stage 3)

## Quality (§11, §14 — not a requirement, drives score)
- Q1 Plans should beat §14 on quarter loss (see DESIGN.md §Planner). Must never break R03–R05. — implemented; loss vs §14 NOT measured by Reviewer (known gap, Engineer's comparison runs pending)

---
# Stage 2 additions (spec: stage-2.md; §refs "Eco/Ver/Plans/Yanks/Freezes/Upgrades/Dash" are its headings)

## Amendments to stage-1 lines
- A1 R03/R04/R05 now count SLOTS (S14–S18) and exclude yanked releases and frozen days. R15–R17 become per-ecosystem (S07–S13). R30 `already_released` and R34 `unknown_release` use "same version" (S08). R35/R39/R43 gain `ecosystem` (S02). R42 gains `ecosystem` param (S04). R50/R51 gain stage-1 import (S23).

## Ecosystems (Eco)
- S01 (Eco) `ecosystem` optional on release, advisory, each scan `packages[]` entry, yank. Absent → `plain`. Any other value (null, "", wrong case, non-string, unknown name) → 422. — carry-over (re-verify in stage 3)
- S02 (Eco) Every record naming a package carries `ecosystem` (also for plain): release, advisory (+GET advisory), deployment `packages[]`, exposure, plan `upgrades[]`, yank answer. — carry-over (re-verify in stage 3)
- S03 (Eco) Deployment `packages` ordered by ecosystem string, then package string (plain code-point comparison). — carry-over (re-verify in stage 3)
- S04 (Eco) `GET /exposures?ecosystem=` ∈ {plain,wren,heron,crane}; else (incl. empty value) 422. Combines with deployment_id/limit/after; order of checks: 404 deployment before 422 params. — carry-over (re-verify in stage 3)
- S05 (Eco) A package is (ecosystem, name): same name in two ecosystems = two packages with separate releases, advisories, exposures, runs, plan groups. A scan may list both; listing the same (ecosystem, name) twice → 422. — carry-over (re-verify in stage 3)

## Versions (Ver)
- S07 (Ver) Per-ecosystem syntax; text not a version of the ecosystem, or > 64 chars → 422, in releases, range bounds (advisory's ecosystem), scan entries, yanks. — carry-over (re-verify in stage 3)
- S08 (Ver) "Same version" = neither older. Used by: already_released (409 on same-version release even if written differently), unknown_release (scan, yank), range membership, `introduced` strictly older than `fixed` (equal-by-order → 422), "newer than running", exposure holding/closing. — carry-over (re-verify in stage 3)
- S09 (Ver) Text preserved as given: release as released; ranges as published; deployment `packages` and exposure `version` as the LATEST scan wrote (updated also when the exposure stays open); upgrade names the release as released; yank answer names the release as released. — carry-over (re-verify in stage 3)
- S10 (plain) as R15/R16. — carry-over (re-verify in stage 3)
- S11 (wren) `N.N.N[-pre][+build]`; pre/build = dot-separated identifiers of `[0-9A-Za-z-]+`; in pre-release an all-digit identifier must be a NUMBER (≤9 digits, no leading zero) else 422; empty identifiers invalid. Order: N.N.N; no-pre NEWER than pre; pre compare left to right: numeric vs numeric by number, alnum vs alnum by string, NUMERIC NEWER than alnum (literal spec; reverse of semver); prefix-shorter older; build ignored (`1.0.0+a` same version as `1.0.0`). — carry-over (re-verify in stage 3)
- S12 (heron) `[N!]N(.N){0,4}[suffix]`, suffix ∈ `a|b|rc`+N or `.post`N / `.dev`N; epoch default 0; release compared padded with zeros (`2.0`=`2.0.0.0.0`; sixth component invalid); suffix order dev < a < b < rc < none < post, same kind by number. `0!2.0` = `2.0`. — carry-over (re-verify in stage 3)
- S13 (crane) `[N:]upstream[-revision]`; upstream starts with digit; upstream/revision chars `0-9A-Za-z.+~`; every digit run ≤ 9 digits, leading zeros allowed; absent revision = `0`; epoch is a NUMBER (no leading zero). Compare epoch, upstream, revision via alternating non-digit/digit runs: digit runs as numbers (empty = 0); non-digit runs char by char with `~` < end-of-run < letters < `.` < `+` (letters by string; NOTE `.` < `+` is the spec's order, not ASCII). `1.2`=`1.2-0`=`0:1.2`=`1.02`; `1.0~rc1`<`1.0`; `1.0.1`<`1.0+`. — carry-over (re-verify in stage 3)

## Plans
- S14 (Plans) Slot accounting: all upgrades of one non-plain (ecosystem, package) to the same version (same by order) share ONE slot regardless of deployment count; each plain upgrade = own slot. Total slots ≤ `slots`. — carry-over (re-verify in stage 3)
- S15 (Plans) ≤ 1 upgrade per (deployment, ecosystem, package). — carry-over (re-verify in stage 3)
- S16 (Plans) Maximality in slots: slots taken < `slots` ⇒ no remaining allowed upgrade that closes an open exposure and fits (a free-rider on an already-taken shared slot always fits). — carry-over (re-verify in stage 3)
- S17 (Yanks/Plans) Upgrade target must be released, NOT yanked (as of plan time), strictly newer (by order) than the running version. — carry-over (re-verify in stage 3)
- S18 (Freezes/Plans) A deployment frozen on the plan's day (from ≤ day ≤ until of any freeze) has no upgrade, whatever its windows. — carry-over (re-verify in stage 3)
- S19 (Plans) An upgrade closes an exposure iff advisory ranges (in ecosystem order) do not contain the version. — carry-over (re-verify in stage 3)

## Yanks
- S20 (Yanks) `POST /yanks` (feed): `{ecosystem?,package,version,day}` exactly; 200 `{"yank":{ecosystem,package,version-as-released,day}}`. Version not released (same-version lookup) → 409 unknown_release; already yanked → 409 already_yanked. Key required; replay; stale_time before state. Raises highest day on 200. — carry-over (re-verify in stage 3)
- S21 (Yanks) A yank changes nothing else: scans may still report a yanked release, exposures/running versions unchanged; only plan eligibility changes. — carry-over (re-verify in stage 3)

## Freezes
- S22 (Freezes) `POST /freezes` (team own, ops): `{deployment_id,from,until,day}` exactly; ints; `from ≥ day`, `until ≥ from` else 422; 201 `{"freeze":{deployment_id,from,until,day}}`. Unknown/other-team deployment → 404 (never 403 for a team). Feed/scanner → 403. Key required; replay; stale_time; raises highest day. Several freezes per deployment allowed; frozen on every day of each (inclusive). — carry-over (re-verify in stage 3)

## Upgrades (import)
- S23 (Upgrades) `POST /_test/import` accepts a stage-1 export (`format "exposure-state/1"`, valid sha256): every package becomes `plain`; day, plans, tokens (current + held), exposures (opened_day/fix_by kept), scans, changes continue. Still 422 + no change for a foreign/tampered doc. Stage-2 export/import round-trips ecosystems, yanks, freezes, idempotency records. — carry-over (re-verify in stage 3)
- S24 (Upgrades) After importing a stage-1 doc, a request repeating a completed key (same caller, path, body) returns the stored stage-1 response VERBATIM (no `ecosystem` added); a key reused with different body/path → 409 idempotency_key_reuse. — carry-over (re-verify in stage 3)

## Dashboard
- S25 (Dash) `GET /dashboard` no token → 200 HTML; no reference to any other host (no CDN/fonts/analytics), all JS/CSS inline or served by the service. — carry-over (re-verify in stage 3)
- S26 (Dash) `dashboard-token` text input; `dashboard-open` button reads `/summary` + `/exposures?limit=50[&ecosystem=]` with `Authorization: Bearer <token>`; `dashboard-refresh` button rereads keeping token and filter. — carry-over (re-verify in stage 3)
- S27 (Dash) `dashboard-error` visible with a message when the token is not the ops token (401 or 403); NO `summary-*` / `exposure-*` shown with it; absent/hidden otherwise (and after a later success). — carry-over (re-verify in stage 3)
- S28 (Dash) Before `dashboard-open` succeeds no `summary-*` or `exposure-*` element is visible (use `hidden`, or don't render). — carry-over (re-verify in stage 3)
- S29 (Dash) `summary-day|open-exposures|overdue|exploited-open|risk` = the five `/summary` fields as plain decimal integers (no separators, no spaces, no units). — carry-over (re-verify in stage 3)
- S30 (Dash) `exposures-ecosystem` `<select>` with exactly 5 options, values `""`,`plain`,`wren`,`heron`,`crane`; choosing reloads exposures for that ecosystem. — carry-over (re-verify in stage 3)
- S31 (Dash) `exposures` container's children are exactly the rows: first 50 of `GET /exposures` in order for the chosen ecosystem; row testid `exposure-{deployment_id}/{advisory_id}`; sub-elements `-package` (`heron libz`), `-version` (exposure `version` text), `-due` (`fix_by` integer), `-state` (`exploited` > `overdue` > `open`). — carry-over (re-verify in stage 3)
- S32 (Dash) Rendering uses `textContent` (versions are user text); works with ids containing `. : - _`. — carry-over (re-verify in stage 3)

## New-endpoint pipeline and durability
- S33 (§4,§12) Yanks/freezes follow R23 order: 401 → 403 → body 422 (incl. Idempotency-Key) → [freeze: deployment 404] → key replay/409 reuse → stale_time → state. Only key-stage-and-later responses recorded. — carry-over (re-verify in stage 3)
- S34 (§2) Yanks, freezes, ecosystems survive kill -9 restart (journaled before response). — carry-over (re-verify in stage 3)
- S35 (§9,§11) Exposure/weight/summary logic unchanged but evaluated with ecosystem order; summary/risk unaffected by yanks/freezes. — carry-over (re-verify in stage 3)

## Quality (not required)
- Q2 Plans exploit shared slots (one slot closes many deployments); free-riders added when a bundle is chosen; frozen/yanked never chosen. — implemented; Engineer measured 51% lower loss than §14 (seed 1), not independently verified.

## Known gaps at 6eb55fc (none a failure)
- G1 Slot-count regression (phase-2 re-pick) covered by the Engineer's unit test and a code read; Reviewer did not build the scenario independently.
- G2 Planner loss vs §14 not independently measured (Engineer's figure only).
- G3 CPU/memory caps (2 vCPU, 3 GiB) not enforced in review runs; hidden harness tests beyond the shipped ones unverified.
- G4 `/tokens` body shape and `/freezes` deployment-404 placement (after the Idempotency-Key check, before replay) are the Architect's reading of ambiguous spec text.
- G5 Free riders are added only when a bundle is chosen; once slots reach 0 a later free ride on a taken bundle is not added (quality only; rule 4 does not require it).

---
# Stage 3 additions (spec: stage-3.md). R01–R51 and S01–S35 carry over (re-verify); lines below are new.

## Requirements
- T01 `POST /releases` accepts optional `requires`: list ≤ 10 entries (> 10, non-list → 422); absent = []. — open
- T02 Each entry is exactly `{"package","range"}` (no `ecosystem` key, no extras); `package` matches the name regex; `range` is exactly `{"introduced","fixed"}` (both keys required), bounds are versions of the RELEASE'S ecosystem or null, ≤64 chars; both versions ⇒ introduced older than fixed (equal-by-order ⇒ 422); both null allowed. — open
- T03 An entry may not name the release's own package (422) and a package may be named at most once per release (422, even with different ranges). — open
- T04 The required package need not have a release (or be run) yet. — open
- T05 The release record (201 body) always has `requires`, `[]` when none; entries and range texts echoed as given. `requires` is part of the idempotency body comparison as sent. — open
- T06 Requirement data is read from the release of the version a deployment runs (same-version lookup, §Versions). — open

## Top-level and `via`
- T07 REQUIRES (a package requires another on a deployment) = the release of the version the deployment runs LISTS it. HOLDS = deployment runs the required package at a version inside the range. — open
- T08 A package a deployment runs is TOP-LEVEL iff no other package it runs REQUIRES it (listing only, holding irrelevant). — open
- T09 Every exposure carries `via` (all exposure bodies: GET /exposures, as_of views, no other): top-level packages from which the exposure's package is reachable by following listed requirements between packages the deployment runs (same ecosystem), including itself when top-level; package NAMES only, sorted in package order, no repeats; `[]` when none reaches it (e.g. cycle with no top-level). — open
- T10 `via` is recomputed on every scan of the deployment (also when only OTHER packages changed) and at exposure open (advisory publication or scan). — open

## Plans (rule 3 third sentence, new rule 4)
- T11 A deployment's upgrades on a day are carried out together: afterwards every requirement of an upgraded package HOLDS and every requirement ON an upgraded package (listed by any package the deployment runs after the upgrades) HOLDS. A requirement of an upgraded package naming a package the deployment does not run does not hold ⇒ that upgrade set is not allowed. Requirements between packages that are both not upgraded are NOT checked. — open
- T12 Rule 3 (windows, not frozen, run package, released + not yanked + strictly newer, ≤1 per deployment+package, ≤ slots slots with shared slots) applies to the whole set, evaluated jointly with the deployment's other upgrades in the plan. — open
- T13 Rule 4: slots taken < `slots` only if no set of upgrades of ONE deployment that rule 3 allows to be added to the plan (jointly with that deployment's upgrades already in the plan, fitting the remaining slots, free riders on taken shared slots costing 0) would close an open exposure. — open
- T14 Spec example: deployment runs libz, api, worker at 1.0.0; clients require libz below 1.1.0; advisory covers libz < 1.1.0; api 2.0.0 requires libz ≥ 1.1.0; worker 2.0.0 requires libz [1.1.0, 2.0.0); libz 1.1.0 and 2.0.0 released. 3 slots (window open) ⇒ upgrades api→2.0.0, worker→2.0.0, libz→1.1.0 (never libz 2.0.0); 2 slots ⇒ no plan upgrade for it (no set fits). Rule 4 binds with slots=3 and a plan < 3 would fail. — open
- T15 The planner never emits an upgrade set violating T11 (final per-deployment validation before responding); plan within 1 s at maximum volume. — open

## Reading the past (`as_of`)
- T16 `GET /exposures`, `GET /summary`, `GET /deployments/{id}` accept `as_of`: integer 0..highest accepted day; anything else (negative, non-numeric, float, empty, > highest, below an import floor) → 422. On /exposures checked AFTER `limit` and `after` (404 for deployment_id first). 401/403/404 still first. — open
- T17 With as_of=t the state is the end of day t: every ACCEPTED request with day ≤ t applied, nothing later. as_of = highest day equals the current view. — open
- T18 /exposures as_of: exposures OPEN at end of t (opened_day ≤ t < closed_day; opened and closed on the same day ⇒ never visible; closed-then-reopened = distinct exposure with new opened_day/fix_by), each with the `version` text and `via` it had at end of t; `exploited` = advisory exploited_day ≤ t; `overdue` = t > fix_by. Other params (deployment_id, ecosystem, limit, after) and ordering behave as without as_of. Team sees only its own; other team's deployment_id → 404. — open
- T19 /summary as_of: `day` = t; open_exposures/overdue/exploited_open/risk from the exposures of T18 with weights on day t (criticality the deployment had on t, ×10 if exploited_day ≤ t, ×5 if t > fix_by). — open
- T20 /deployments/{id} as_of: criticality and windows as of end of t (changes with day ≤ t), packages as the latest scan with day ≤ t reported (texts as written, ecosystem order), `last_scan_day` = that scan's day, null when no scan ≤ t. Same visibility rule as today (team own, ops any). — open
- T21 History survives restart (kill -9) and is part of export/import (stage-3 round trip has the same history and floor). Reset clears history; as_of floor 0. — open

## Upgrades (imports)
- T22 `POST /_test/import` accepts a stage-2 export (`exposure-state/2`, valid sha256): releases get `requires: []`, ecosystems kept, yanks/freezes/plans/tokens/idempotency continue; stored responses replay VERBATIM (no `requires` added). Exposures continue with `via` computed (no requirements ⇒ each package top-level, `via` = [package]). — open
- T23 After such an import `as_of` below the document's highest accepted day → 422 (all three endpoints); at/above → served from the imported state forward. (Same floor applied to `exposure-state/1` imports.) — open
- T24 Stage-1 import and stage-2 behaviour still work; invalid doc → 422, state untouched. — open

## Quality (not required)
- Q3 Plans use joint closure sets with slot-cost accounting (shared bundles), maximising net avoided loss per slot; fall back safely under a time budget.
