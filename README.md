# Dark Factory — Exposure track

**Team:** Ahmad Adnin (solo), Kulim, Malaysia
**Track:** `exposure`
**Stage reached:** 2 of 4 — `stage-1/` and `stage-2/` are complete, built entirely by a four-seat band in Band Desktop.

This repository is my entry to the Starfield Labs × BAND **Dark Factory Hackathon** (Dec 2026). I designed the factory: the seats, their mandates and the way work is dispatched. The band of coding agents wrote every line under `stage-1/` and `stage-2/`, working in one Band room with no human input except one dispatch message per stage.

## How to read this repository

| Path | What it is |
|---|---|
| `FACTORY.md` | The factory: seats, design choices, what failed, measured time and model spend, how bad work is caught. Enough to stand it up again. |
| `mandates/` | One generic mandate per seat (`ceo.md`, `architect.md`, `engineer.md`, `reviewer.md`), each naming its harness, model and effort. |
| `room.json` | The judged run's Band room, downloaded unchanged ("Download full room transcript"). |
| `usage.json` | Tokens used by the four seats in the judged run (`python -m harness usage`, seat sessions only). |
| `stage-1/` | Exposure service, stage 1: HTTP API, durable journal, patch planner. Dockerfile + RUN.md. |
| `stage-2/` | Stage 1 carried forward and extended: four ecosystems, shared upgrade slots, yanks, freezes, stage-1 state import, and the ops dashboard at `/dashboard`. |

Each stage folder is a complete service on its own. Build and run one with its `RUN.md`, for example:

```sh
cd stage-2
docker build -t exposure-stage-2 .
docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage-2
# then open http://127.0.0.1:8080/dashboard
```

## Results on the shipped checks (isolated mode, run by the Reviewer seat)

| Folder | Suites passed | Claimed stage |
|---|---|---|
| `stage-1/` | stage 1: 8/8 | 1 |
| `stage-2/` | stage 1: 8/8, stage 2: 12/12 | 2 |

Stage 3 was dispatched but stopped when the Claude subscription's session limit cut every seat off mid-build. Nothing outside the band may restart a judged run, so the unfinished `stage-3/` is not included. `FACTORY.md` explains.

## The commit history

Commits under `stage-1/` and `stage-2/` are the seats' own (authors `Architect`, `Engineer`), unchanged and not rebased. My only commit adds this README, `FACTORY.md`, `mandates/`, `room.json`, `usage.json`, and removes the unfinished `stage-3/` the band had started.
