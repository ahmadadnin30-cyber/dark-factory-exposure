# FACTORY.md — a four-seat lights-out software factory

One dispatch message per stage goes in. A reviewed, check-passing service folder comes out. The band plans, builds, reviews and closes each stage on its own.

## 1. The seats

| Seat (handle) | Harness | Model | Effort | Owns | Never does |
|---|---|---|---|---|---|
| **CEO** (`@ceo`) | Claude Code | `claude-sonnet-5-5` | medium | The objective. Restates it, adds every seat to the room, splits the stage into work items, pastes the full spec into each handoff, decides when a stage is done. | Write product code, overrule a failed check, ask the human anything. |
| **Architect** (`@architect`) | Claude Code | `claude-sonnet-5-5` | medium | The design and a numbered requirement checklist (one line per rule in the spec, with section refs). Signs off each line as met or a known gap. | Write product code. |
| **Engineer** (`@engineer`) | Claude Code | `claude-sonnet-5-5` | high | The code: implementation, its own tests written from the spec, Dockerfile, RUN.md, commits. | Special-case sample inputs, edit or skip checks, amend or rebase. |
| **Reviewer** (`@reviewer`) | Claude Code | `claude-sonnet-5-5` | medium | Acceptance. Clean build, the event harness (one run at a time, isolated mode for the final check), its own probes for rules no check covers. | Change product code, accept a claim without its own evidence. |

The mandates in `mandates/` are generic: they describe roles, handoffs and evidence, not this track. They name no endpoint, field, error code or test id.

**Why four seats, and why these roles.** Each role is the one a human team would not let the author play. The person who writes the code does not judge it (Engineer vs Reviewer). The person who reads the whole spec keeps a list of every rule, so that nothing the shipped checks don't ask about gets dropped (Architect). And one seat owns "done" (CEO), so the band neither stops early nor drifts into the next stage. The Engineer runs at high effort because it carries the most work; the other three run at medium to stretch one subscription session window.

## 2. How a stage flows

1. **Dispatch (the only human input).** The human posts one message to `@ceo`: the stage number, the spec path, the result repo, the check command, and "stop when this stage is final".
2. **CEO** restates the objective and the definition of done, then hands the **full spec text, verbatim, in numbered parts** to all three seats at once. Handoffs never say "see above".
3. **Architect** commits `DESIGN.md` and `CHECKLIST.md` into the stage folder (stage 1: 51 lines, R01–R51; stage 2: +35, S01–S35; stage 3: +44, T01–T44).
4. **Engineer** builds in parallel from the spec and the design, writes its own tests, runs the harness, and commits under its own name.
5. **Reviewer**, while the Engineer works, writes independent probes from the spec. When it gets a revision id, it builds from clean, runs the harness in isolated mode and its probes, and posts **APPROVE** or a rejection with the evidence.
6. **CEO** closes the stage only when there is a Reviewer approval with check output **and** the Architect's sign-off on every checklist line. Then the Engineer copies the folder forward (no nested `.git`) for the next stage, and the CEO posts a stage report and stops.

Every commit is made with `git -c user.name="<Seat>"`, so the history shows who did what.

## 3. How the factory catches bad work (real examples from the judged run)

- **Stage 1, planner wasted a slot.** In review of `da8672c`, the band found that when every upgrade that closes an exposure scored net-negative, a non-closing upgrade could win the ranking and waste a maintenance slot. The CEO sent it back, and the Engineer fixed it in `c7d1077` with a new test (`a closing upgrade outranks a non-closing one`). Only then did the Reviewer approve.
- **Stage 2, one shared slot charged twice.** The Architect's code read of `098cab1` found that the planner's second phase re-picked a (package, version) bundle the first phase had already taken and charged it a second slot. That is a rule violation the shipped checks did not catch. The Engineer fixed it in `6eb55fc` with a test that fails before the fix.
- **Stage 2, review on a dirty tree refused.** The Reviewer saw an uncommitted edit under its harness run ("provenance: working-tree") and refused to approve until the Engineer committed. Then it redid the run on the clean revision.
- **Stage 2, check order.** The idempotency-key check on one endpoint was moved before the not-found check, to match the spec's ordering rule.
- **Stage 3, planner rejected.** The Reviewer rejected the stage-3 planner (`adfa596`) with evidence: its wall-clock deadlines cut plans short, so a 1000-slot plan held 311 upgrades when more than 412 were legal (a rule-4 violation that would vary from machine to machine), and `/plans` ran close to 1 s. The CEO passed the rejection on unchanged. The Engineer replaced the deadlines with a deterministic work bound in `0d4e369`: the same plan now holds 1000 upgrades and answers in 0.5–0.65 s over HTTP. The Reviewer approved the new revision.
- **Stage 3, export speed.** The CEO flagged a slow export on a long history (3.3 s on 180 days). The Engineer moved history deltas to apply time and made the export single-pass in `5b818ca` (about 0.3 s).

## 4. Measured results, time and spend (judged runs, 17–19 Dec 2026, times UTC)

| Stage | Dispatched | Final (CEO report) | Wall time | Result (Reviewer, isolated) |
|---|---|---|---|---|
| 1 | 17 Dec 00:31 | 00:46 | ~15 min | stage 1 8/8 → claims 1 |
| 2 | 17 Dec 12:45 | 13:08 | ~23 min | stage 1 8/8, stage 2 12/12 → claims 2 |
| 3 | 18 Dec 21:16 | 19 Dec 00:39 | ~73 min of work | stage 1 8/8, stage 2 12/12, stage 3 6/6 → claims 3 |

Stages 1 and 2 ran in one room (`room-1.json` = `room-2.json`); stage 3 ran in its own room (`room-3.json`). Stage 3 took 3 h 23 min from dispatch to the CEO's report: about 73 minutes of work, with a pause in between while the Claude subscription's session window reset (21:49 to 23:59). After the reset the human posted one resume message to `@ceo` ("The session limit has reset. Please continue stage 3 from where the band stopped."), with no hints, and the band carried on from its own room state. That is the only message besides the stage dispatches. The gap between stages 1 and 2 is the human's: the machine running the band was offline, so the stage-2 dispatch went out late.

**Plan quality (Exposure score):** on simulated quarters (the harness's world generator, 200 deployments), the band's planner lost **37–42% less than the spec's starting policy at stage 1** (seed 1: 71.9M → 45.2M; seed 2: 71.7M → 41.2M) and **51% less at stage 2** (seed 1: 86.3M → 42.6M). These are the Engineer's measurements, reported in the room. At stage 3 the planner also honours upgrade requirements and upgrade sets (rules 3 and 4), checked against a brute-force verifier and an oracle of the spec's starting policy.

**Tokens (`usage.json`, the seat sessions for stages 1–3):** `claude-sonnet-5-5`: 678,652 output, 101.0M cache-read, 2.81M cache-write and 1,252 uncached input tokens. At Sonnet-class API list prices ($3/M input, $3.75/M cache write, $0.30/M cache read, $15/M output) that is about **US$51**. It actually ran on a Claude subscription, so there was no per-token bill, and the subscription's 5-hour session limit was the real constraint (see §6).

**Machine:** one ThinkPad A475 laptop (4 cores, 7.2 GB RAM, Linux Mint 22), Docker, Band Desktop 0.6.3, Claude Code 2.1. Models run in the cloud; builds and checks run locally.

## 5. Stand it up

1. Install Band Desktop (`band` + `jam` .deb), Docker, and Claude Code signed in. Run `band init` and `band plugin install`.
2. Create the four agents (repeat per seat):
   ```sh
   band agent create --name "CEO" --handle ceo --cwd <workspace> \
     --transport claude-code-cli --spawn-command $(which claude) \
     --runtime-model claude-sonnet-5-5 --runtime-effort medium \
     --claude-permission-mode bypassPermissions --claude-context-mode local_config
   band agent instructions set --as <you>/ceo --instructions-file mandates/ceo.md
   ```
   Engineer gets `--runtime-effort high`. Use `local_config`, not `bare`: bare mode starts Claude Code without your login. Keep `~/.claude/CLAUDE.md` empty so nothing outside the mandates steers the seats.
3. `band chat new --as <you>/ceo --with <you>/architect --with <you>/engineer --with <you>/reviewer`, then add yourself.
4. Post one dispatch per stage to `@ceo` (see §2). Wait for the CEO's stage report before dispatching the next stage.

## 6. What we changed along the way

- **Open-weight models first.** The first design ran all four seats on OpenCode through an OpenAI-compatible gateway (glm-5.4, step-5-preview, mimo-v2.6-pro, minimax-m4). The gateway started answering 429 for every model and stayed down for days, so the band moved to Claude Code. The mandates carry over unchanged apart from their header lines.
- **One stage per dispatch.** After a practice run on the toy track (4/4 stages in ~16 min), run 1 got all four stages in a single dispatch. It finished stage 1, then ran into the subscription's session window inside stage 2. Since then every stage gets its own dispatch, and the three non-coding seats run at medium effort to stretch each window.
- **A fresh room for stage 3.** The first stage-3 attempt in the stage-1/2 room met the session window 11 minutes in (it is visible at the end of `room-1.json`). Stage 3 was dispatched again in its own room with fresh seat memory, and the band finished it there, with the one resume message described in §4.
- **The CEO keeps a heartbeat.** The CEO seat schedules its own 30-minute check of the room while the other seats work, and follows up with any seat whose answer has not reached it (in stage 3 it re-asked the Reviewer for a verdict that got lost in the session-window pause).
- **Laptop pressure.** Four agents plus Docker builds on 7 GB of RAM pushed the load to ~8. The "one check at a time" rule in every mandate kept checks from timing out.
