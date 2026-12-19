# Dark Factory — Exposure track

**Team:** Ahmad Adnin (solo), Kulim, Malaysia
**Track:** `exposure`
**Stage reached:** 3 of 4. `stage-1/`, `stage-2/` and `stage-3/` are complete, built entirely by a four-seat band in Band Desktop.

This repository is my entry to the Starfield Labs × BAND **Dark Factory Hackathon** (Dec 2026). I designed the factory: the seats, their mandates and the way work is dispatched. The band of coding agents wrote every line under `stage-1/`, `stage-2/` and `stage-3/`, working in Band rooms where the human only dispatches the stage.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, design choices, what we changed along the way, measured time and model spend, how bad work is caught. Enough to stand it up again. |
| `mandates/` | One generic mandate per seat (`ceo.md`, `architect.md`, `engineer.md`, `reviewer.md`), each naming its harness, model and effort. |
| `room-1.json`, `room-2.json` | The Band room for stages 1 and 2 (one room, so the two files are the same download), unchanged ("Download full room transcript"). |
| `room-3.json` | The Band room for stage 3, unchanged. |
| `usage.json` | Tokens used by the four seats across stages 1–3 (`python -m harness usage`, seat sessions only). |
| `stage-1/` | Exposure service, stage 1: HTTP API, durable journal, patch planner. Dockerfile + RUN.md. |
| `stage-2/` | Stage 1 carried forward and extended: four ecosystems, shared upgrade slots, yanks, freezes, stage-1 state import, and the ops dashboard at `/dashboard`. |
| `stage-3/` | Stage 2 carried forward and extended: upgrade requirements and upgrade sets in the planner, `via` on exposures, `as_of` time travel on exposures, summary and deployments, export `exposure-state/3` with delta-encoded history, and stage-2 state import. |

Each stage folder is a complete service on its own. Build and run one with its `RUN.md`, for example:

```sh
cd stage-3
docker build -t exposure-stage-3 .
docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage-3
# then open http://127.0.0.1:8080/dashboard
```

## Results on the shipped checks (isolated mode)

| Folder | Suites passed | Claimed stage | Run by |
|---|---|---|---|
| `stage-1/` | stage 1: 8/8 | 1 | Reviewer |
| `stage-2/` | stage 1: 8/8, stage 2: 12/12 | 2 | Reviewer |
| `stage-3/` | stage 1: 8/8, stage 2: 12/12, stage 3: 6/6 | 3 | CEO, confirmed by the Reviewer |

No leaks and no fabrications in any run. On top of the shipped checks, the stage-3 folder has 130 unit tests of the band's own (130 pass, 3 skipped) and the Reviewer's own probes: 200 random small worlds with no rule-3 or rule-4 violations, and an `as_of` comparison for every day of a history.

## The commit history

Commits under `stage-1/`, `stage-2/` and `stage-3/` are the seats' own (authors `Architect`, `Engineer`), unchanged and not rebased. My own commits add this README, `FACTORY.md`, `mandates/`, the room files and `usage.json`.
