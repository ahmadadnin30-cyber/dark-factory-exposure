# Exposure, stage 3: build and run

Needs only Docker. The service uses the Python standard library; nothing is fetched at run
time and nothing needs configuring by hand.

```sh
docker build -t exposure-stage-3 . \
  && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-data:/data exposure-stage-3
```

Then `curl http://127.0.0.1:8080/health` answers `200 {"status":"ok"}`.

- `PORT` is the port the service listens on inside the container (default 8080).
- State is kept in `/data` (`DATA_DIR` to change it) in an append-only journal that is
  fsynced before each response, so it survives `docker restart` and `kill -9`. Mount a volume
  there, as above, to keep it past the container's removal.
- The ops dashboard is at `http://127.0.0.1:8080/dashboard` (served by the service itself, no
  external assets; enter the ops token and press Open).
- `GET /exposures`, `GET /summary` and `GET /deployments/{id}` take `as_of=<day>` to read the fleet as it stood at the end of that day. `/_test/export` writes `exposure-state/3` (history included) and `/_test/import` also takes stage-2 and stage-1 exports.
- The service starts empty. `POST /_test/reset` loads a fleet; see the stage spec.

Tests (need Python 3.12 on the host, no other dependencies):

```sh
python3 -m unittest discover -s tests -v   # about two minutes; the browser tests skip without chromium
```
