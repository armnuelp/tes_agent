# Vehicle Telemetry Monitor

A local-only, three-vehicle telemetry simulator and monitoring dashboard. Python/FastAPI and SQLite receive, validate, persist and broadcast measurements; plain HTML/CSS/JavaScript displays the live fleet.

**No public listener, Docker, Node.js, external database, hosted map/chart library or paid service is required.** Keep the service bound to loopback: the executable explicitly listens on `127.0.0.1` only.

## Requirements

- Python 3.11 or later
- `python3`, `venv`, and pip
- Internet access only to install the pinned Python dependencies the first time

## Install and run

From this directory:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -c constraints.txt -r requirements.txt
.venv/bin/python -m app.main
```

Open <http://127.0.0.1:8000/> on the same machine. This project does not bind public interfaces or configure a reverse proxy. Stop with Ctrl+C. By default the persistent SQLite file is `data/telemetry.sqlite3`; the parent directory is created at server startup. To choose a different database, use `--db`:

```sh
.venv/bin/python -m app.main --port 8000 --db data/demo.sqlite3
```

In another terminal, start three concurrent one-second simulators:

```sh
.venv/bin/python simulator.py
```

The simulator deterministically exercises normal values and injected faults during its initial cycle; subsequent faults are occasional. Stop it with Ctrl+C. To run a clean stream, a bounded demo, or a repeatable seed:

```sh
.venv/bin/python simulator.py --seconds 30 --fault-rate 0
.venv/bin/python simulator.py --seconds 60 --seed 23 --fault-rate 0.1
```

Each vehicle is generated and transmitted independently. Faults include a repeated sample, invalid voltage, a missing field, an out-of-order time, a skipped connection, and overtemperature/overcurrent threshold events. Transport failures/timeouts are caught and logged; they do not terminate the simulator.

## Tests and verification

No pytest or test-only library is required. The standard-library test runner uses the installed `httpx` dependency with FastAPI's test client:

```sh
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python tests/integration_smoke.py
.venv/bin/python -m pip check
node --check static/dashboard.js   # Optional static JavaScript parse check
```

The integration smoke test allocates an ephemeral loopback port, writes its database under `.scratch/`, launches a separate local server and simulator, checks streaming, all three devices, injected faults, offline transitions, and samples process RSS/CPU. It shuts down its own test server on completion. No other application is modified.

## API

- `POST /api/telemetry` — accepts one strict JSON telemetry object; returns `201` for accepted samples, `200` for duplicates, `409` for out-of-order values, `413` for oversized bodies, `415` for another content type, and `422` for invalid values.
- `GET /api/devices` — latest values, cumulative Wh and liveness for each fixed device (`VEH-001`–`VEH-003`). A device is online only after a valid sample and becomes offline at five seconds without one.
- `GET /api/devices/{device_id}/history?limit=120` — retained chronological records (limit 1–500).
- `GET /api/devices/{device_id}/alerts?limit=100` — recent threshold-crossing alerts (limit 1–100).
- `WS /ws` — read-only snapshot and live updates; status updates continue during telemetry silence, and reconnecting clients get history and alert backfill.

Timestamps must be ISO-8601 strings with a UTC offset. Ingestion permits up to 5 seconds of future skew and 30 seconds of historical delay. Values are bounded and reject unknown/missing fields, booleans-as-numbers, non-finite floats, timezone-naive timestamps and non-JSON data.

Energy uses trapezoidal integration of adjacent power samples: average(Pₙ₋₁, Pₙ) × actual elapsed seconds ÷ 3600. It accumulates only across consecutive samples at most five seconds apart; a long/offline gap is not interpolated. The UI labels this cumulative energy; with only one sample, energy is zero because no interval has elapsed yet.

Alerts are generated when temperature exceeds 85 °C or current exceeds 100 A, once per threshold excursion. The latest 100 alert records per vehicle are retained. History is capped to 20,000 records per vehicle by default; its running energy stays with the newest row and is not recalculated on history cleanup.

## Architecture

```text
simulator.py (3 independent producers; stdlib HTTP)
             │ POST JSON every second
             ▼
app/main.py (FastAPI validation, loopback service, liveness, WS hub)
             │ parameterized single-writer transaction
             ▼
app/store.py (SQLite: indexed rolling telemetry + cumulative Wh + alerts)
             │ snapshot / bounded live events / history backfill
             ▼
static/index.html + dashboard.css + dashboard.js (vanilla browser client)
```

SQLite transactions make sample insertion, energy update, history pruning and threshold alerts atomic. A unique `(device_id, timestamp)` plus a retained duplicate lookup and per-device increasing sequence prevent duplicate/old samples from adding energy again. One SQLite connection is used by a single Uvicorn worker; WAL and a brief busy timeout aid local readers. The live broadcast uses bounded queues, drops obsolete deltas in favor of a complete snapshot, caps WebSocket clients, and times out stalled sends. The dashboard keeps only 60 samples per vehicle and reconnects with jittered exponential backoff.

## Security

- Fixed device identifiers, Pydantic field/range/type validation, a bounded request body, and a strict timestamp window.
- SQLite SQL uses bound parameters; the table/schema names are never derived from request data.
- No authentication is built in. This is intentionally a local simulator/demo, not an internet-facing service. **Do not expose it publicly**; loopback-only binding is enforced.
- Same-origin HTTP/WebSocket policy, trusted-host checks, CSP, `nosniff`, frame-denial and referrer policy.
- Browser output is rendered via `textContent`/DOM nodes, not HTML interpolation; no external JavaScript or chart package is loaded.
- No secrets, telemetry data, or persistent test databases are included in version control. `.gitignore` excludes environments, local databases, logs, and scratch files.

## Known limitations / operational decisions

- Single-process SQLite deployment, at most 16 simultaneous WebSockets, one-second simulator cadence and bounded one-second test workload. This is designed for the stated small machine, but **is not a multi-worker, production fleet-ingestion service or long-duration capacity benchmark**.
- Liveness is in-memory and starts offline on process restart, even though history/energy persist. Vehicle simulator state also restarts from its seeded initial values.
- Duplicate retries while the matching sample is retained return `200`. Once a duplicate's old row has expired, its timestamp remains rejected as out-of-order (`409`); neither case re-adds energy.
- Only threshold crossings are logged; an already-active threshold condition is not repeatedly appended. Alert acknowledgment, account permissions, user management, remote access, configurable thresholds, maintenance tooling and a UI for database export are out of scope.
- SQLite durability depends on the underlying filesystem and ordinary backup practice; this demo does not maintain backups.
- The chart deliberately labels independent power and temperature scales, but does not provide a pointer tooltip, export, or geographic map.
- The 34-test suite includes deterministic unit/API/WebSocket checks. The recorded integration smoke is a short loopback test, not a measured sustained-load or 512 MiB exhaustion test. Resource measurements vary with runtime/host.

## Project tree

```text
app/                         FastAPI app and SQLite store
static/                      responsive dark dashboard (HTML/CSS/JS)
tests/test_system.py         ingestion, validation, energy, alert tests
tests/test_stream.py         WebSocket, origin, restart and API tests
tests/test_simulator.py      simulator tests
tests/test_reliability.py    rollback, bounds, busy DB, payload and hub tests
tests/integration_smoke.py   live simulator/server test and resource sample
simulator.py                 three independent simulated vehicles
requirements.txt             exactly five pinned direct dependencies
constraints.txt              Starlette/httpx test-client compatibility pins
```
