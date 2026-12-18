# Exposure stage 3 — requirement checklist (stage-1 R01–R51 and stage-2 S01–S35 carry over; stage-3 lines T01–T40 below; A = amendments)

Section names refer to `spec/stage-3.md` (Req, Top, Plans, Past, Upg, Pol); §n refer to stage-1. Status maintained by Architect; all lines open until Reviewer approves.

## Amendments to earlier lines
- A1 R03/R04/R05/S14–S18: rule 3 gains the joint-requirement sentence (T20), rule 4 is replaced by the joint-set rule (T23). Slot accounting (S14) unchanged.
- A2 S02/S23: exposure views gain `via`; release records gain `requires`; export format is `exposure-state/3` (T08, T30).

## Work item WI-1 — requires, `via`, export /3, stage-2 import (Req, Top, Upg)
Acceptance: release with `requires` accepted/validated; records always show `requires`; every exposure carries correct `via`; export/import round-trips; stage-2 doc imports with replay verbatim.
- T01 (Req) `requires` optional on `POST /releases`: list of ≤10 objects exactly `{package, range}`. >10, `null`, non-list, unknown key (incl. `ecosystem`), missing key → 422.
- T02 (Req) Each requirement's `package` matches the name regex; it names a package OTHER than the release's own (equal → 422); at most once per release (duplicate → 422). Target need not have a release.
- T03 (Req) Requirement `range` per §3 in the release's ecosystem order: both keys required, bounds valid versions of that ecosystem (≤64 chars), `introduced` older than `fixed` (equal/newer → 422); both null allowed.
- T04 (Req) Release record and response always have `requires` (`[]` when none or omitted), in request order, range bounds as published. Same-version re-release → 409 `already_released` regardless of `requires`.
- T05 (Req, §12) Idempotency: omitted `requires` vs `[]` are different bodies (same key → 409 `idempotency_key_reuse`); same body replays; compare by canonical JSON.
- T06 (Req) "requires on a deployment": a package requires another on a deployment when the RELEASE of the version it runs lists it. Evaluated at read time from the running version's release (a rescan to another version changes the edges).
- T07 (Top) Edge A→B iff A is run, A's running release lists B, and B is run (holds or not is irrelevant). Top-level = run packages with no incoming edge. Requirements to packages not run are not edges.
- T08 (Top) Every exposure (ops and team views, GET /exposures, as_of too) has `via`: top-level packages from which the exposure's package is reachable along edges, itself included when top-level; package names, string order, no repeats; `[]` when none.
- T09 (Top) Cycle handling: A↔B with no top-level above → `via` `[]` for both; with top-level T requiring A → `["T"]`; self-loop impossible (T02). Diamond/duplicate paths yield no duplicates. `via` is updated by a rescan (changed packages/versions) without changing `opened_day`/`fix_by`.
- T10 (Top) Requirements stay within one ecosystem: `via` of an exposure in `heron` lists only `heron` names; a same-named package in another ecosystem is never a node.
- T11 (Upg) `POST /_test/import` accepts stage-2 exports (`exposure-state/2`, valid sha256): releases get `requires: []`, packages keep ecosystems, highest day/plans/freezes/yanks/tokens/held tokens/idem continue; quarter continues from the export.
- T12 (Upg) Responses completed before the export replay VERBATIM (no `requires`/`via` added); key reuse with different body/path → 409; stage-1 documents still import (chain /1→/2→/3). Anything else → 422, state untouched.
- T13 (Upg) Stage-3 export is `exposure-state/3` including history; export→import (also across process restart) reproduces every GET, including as_of (T31).
- T14 (§2,§12) Release with `requires`, scans, import survive `kill -9`; replay deterministic.

## Work item WI-2 — planner: rules 3/4 joint upgrades, starting policy (Plans, Pol)
Acceptance: no emitted plan violates rule 3 incl. joint requirement sentence; maximal per new rule 4; brute-force verifier passes on small random fleets; loss ≤ policy oracle on seeded quarters; plan call ≤1 s at max volume.
- T20 (Plans r3) After a deployment's upgrades in the plan are applied together, every requirement of an upgraded package (of its NEW release) holds, and every requirement on an upgraded package (from any run package's post-upgrade release, upgraded or not) holds. "Holds" = target is run at a version inside the range (a target the deployment does not run → does not hold).
- T21 (Plans r3) Only pairs with at least one upgraded side are checked; untouched broken pairs are ignored; an upgrade that repairs a currently broken requirement is allowed. Check is on the UNION of the plan's upgrades for that deployment evaluated at post-upgrade versions (intermediate states ignored).
- T22 (Plans r3) All stage-2 constraints remain: window, not frozen, runs package, target released + not yanked + strictly newer (by ecosystem order), ≤1 upgrade per (deployment, package), ≤ `slots` slots with shared slots (S14).
- T23 (Plans r4) A plan takes fewer than `slots` slots only when NO set of upgrades of one deployment, that rule 3 allows to be added to the plan together (union with its existing upgrades, new slot cost ≤ remaining), would close an open exposure not already closed by the plan. A single lone upgrade being illegal does not excuse the plan; the joint set must be searched.
- T24 (Plans) Spec example: libz/api/worker 1.0.0; both clients require libz <1.1.0; advisory on libz <1.1.0; api 2.0.0 requires libz ≥1.1.0; worker 2.0.0 requires libz [1.1.0, 2.0.0); libz 1.1.0 and 2.0.0 released; window, 3 slots → plan upgrades all three (libz→1.1.0, api→2.0.0, worker→2.0.0), NOT libz 2.0.0. 2 slots → empty plan (exposure may stay open). 1 slot/0 slots → empty.
- T25 (Plans) An upgrade may close one exposure while opening another (not forbidden); closing means the advisory's ranges do not contain the new version (S19).
- T26 (Pol) Starting-policy semantics as test oracle: ranked walk (weight desc, dep id, adv id); an upgrade is added only if rule 3 allows adding it to the plan; version = oldest that closes the exposure and that rule 3 allows; nothing closes → passed over; after an add walk again; when a walk adds nothing take the first listed exposure closable by a rule-3-legal SET of its deployment, add such a set with the fewest upgrades, walk again; stop when none.
- T27 (Plans) Joint search bounded: node cap per (deployment, seed) and plan deadline; legality (T20–T22) is never skipped; every emitted plan is re-validated before returning. Plan call ≤1 s at 300 deployments x 30 packages, 600 advisories, 3,000 releases with `requires` on many releases.
- T28 (Plans) Cycles in the requires graph (A requires B, B requires A) terminate (visited sets); mutual requirements force both to be upgraded together or neither.
- T29 (Plans) Determinism and order: `upgrades` sorted as in stage 2; slots 0 → 201 with `[]`; one plan per day (409) unchanged.

## Work item WI-3 — history: `as_of` on exposures, summary, deployments (Past)
Acceptance: `as_of` at every day 0..highest reproduces what the live endpoint returned at end of that day (differential test against a recorded timeline); `as_of==highest` equals the no-`as_of` response; <1 s at max volume.
- T31 (Past) `as_of`: plain decimal integer 0..highest accepted day on `GET /exposures`, `GET /summary`, `GET /deployments/{id}`; non-integer, negative, empty, `+1`, `1.0`, repeated, or > highest → 422 `validation_failed`.
- T32 (Past) Validation order on `GET /exposures`: 401/403, `deployment_id` 404 (incl. other team's), then `limit` and `after` 422s, then `as_of` 422 (any 422 has the same code; relative order matters only against 404). On the other two: token, role, path 404, then `as_of`.
- T33 (Past) State as at end of `as_of`: after EVERY accepted request with `day <= as_of`, nothing later; same-day requests all included (final state of that day). Scans, changes, advisories, releases, exploit flags all honoured by day.
- T34 (Past) As-of exposures: those open at end of the day; `opened_day`/`fix_by` unchanged; `version` and `via` as they were then; `exploited` iff `exploited_day <= as_of`; `overdue` iff `as_of > fix_by`. An exposure opened and closed the same day is absent; closed then reopened later is the new exposure with its own `opened_day`.
- T35 (Past) Every other query parameter applies as without `as_of` (`deployment_id`, `ecosystem`, `limit`, `after`, `has_more`, team scoping, ordering).
- T36 (Past) As-of summary: `day = as_of`; `open_exposures`, `overdue`, `exploited_open`, `risk` from those exposures; weights on day `as_of` (§11): criticality the deployment had then x severity x10 if `exploited_day <= as_of` x5 if `as_of > fix_by`. Unqualified summary unchanged (highest day).
- T37 (Past) As-of deployment: criticality and windows it had at end of that day (changes with `day <= as_of`), packages and `last_scan_day` of its latest scan up to that day (`null`/`[]` when none), `team_id`/`deployment_id` as always; team callers still 404 for other teams.
- T38 (Upg) After a stage-2 import, `as_of` must be >= the highest `day` the document records (floor); lower → 422; days at or above the floor work with the imported state as base; reset and stage-3 imports have floor 0.
- T39 (Past) History survives restart and compaction (replay of WAL and of `/3` snapshots): as_of answers identical before and after `kill -9`.
- T40 (§2) Memory/CPU at max volume (180 days, 300 deployments, 30 packages per scan each day, 600 advisories): as_of calls ≤1 s, memory within 3 GiB.

## Work item WI-4 — integration, regression, delivery
Acceptance: Reviewer's stage-1/2/3 harness runs; stage-1/stage-2 behaviours unchanged except documented amendments; image builds; kill -9 test; dashboard unaffected.
- T41 Regression: all R/S lines still pass (stage-2 test suites + new tests); stage-2-shaped requests (no `requires`, no `as_of`) behave as before except responses gain `requires` and `via`.
- T42 Dashboard unchanged and still exposes S25–S32 (ignoring `via`).
- T43 Dockerfile/RUN.md in `stage-3/` build and start with one command; `PORT` honoured; `/health` <60 s; data volume kept across restart.
- T44 Tests added in `stage-3/tests/`: requires validation, via (incl. cycle/diamond/rescan), joint planner (T24 plus brute-force rule-4 verifier and policy oracle), as_of differential, import /2 compat, export round-trip.

## Edge cases flagged for Engineer and Reviewer
1. A requirement whose target is not run can never hold: upgrading an owner to a release requiring a package the deployment does not run is illegal. Requirements are read from the release, so a package at a version that lists nothing requires nothing.
2. A requirement ON an upgraded package from a non-upgraded run package (its current release) must hold after the upgrade: that is what forces joint client upgrades.
3. `via` is by requires edges not by holding; a broken requirement still links the packages.
4. As_of at a day where a rescan happened later the same day: same-day last state wins; plan days do not change deployments (only scans do).
5. Stage-2 import: before the floor no history exists; the base entry carries the exported current values.
6. Same-version re-release with different `requires` is still 409; two same-version releases written differently cannot differ in `requires`.
7. Rule 4 "open exposure" excludes those already closed by the plan's existing upgrades of that deployment (my reading; flag if Reviewer disagrees).
