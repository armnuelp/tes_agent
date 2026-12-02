# Verification results

Executed in `/home/ubuntu/benchmark/tes_agent` on 2026-12-02 UTC with Python 3.14.9.
These are observed results, not projected output.

## Automated suite

```text
Command: .venv/bin/python -W default -m unittest discover -s tests -q
Result: 34 tests passed; exit 0
```

Coverage includes strict types/ranges/missing and extra fields; non-finite and
oversized/chunked input; hostile SQL/script strings; timestamps; duplicate and
out-of-order handling; energy integration/gaps/retention/restarts; threshold
crossings and alert bounds; SQLite rollback and busy responses; liveness;
three-device independence; WebSocket snapshots, backfill, status silence,
reconnection boundaries, origin/host controls, queue bounds and connection caps.

The only warning seen under `-W default` is a deprecation warning inside the
third-party Starlette `TestClient` involving an AnyIO alias. The normal run is
clean and all assertions pass.

## Live loopback integration and resource sample

```text
Command: .venv/bin/python tests/integration_smoke.py
All injected fault and threshold cases observed.
Live vehicle IDs: VEH-001, VEH-002, VEH-003
Simulator accepted messages: 36
Server RSS sampled peak: 52.9 MiB
Server CPU average during simulation: 0.93% of one core over 17.1 s (final run)
WebSocket offline transition: all three vehicles offline
Integration smoke: PASS
Test server stopped (return code): -15
Result: exit 0
```

Return code `-15` is the harness's intentional SIGTERM after every assertion,
not an application crash. This resource sample is a short functional run on the
current host and is not a sustained-load benchmark.

## Dependency and static checks

```text
Command: .venv/bin/python -m pip check
Result: No broken requirements found. Exit 0.

Command: node --check static/dashboard.js
Result: no syntax errors. Exit 0.
```

Node.js is not a project/runtime requirement; the pre-existing executable was
used only as an optional JavaScript parser during verification.

## Browser QA

A real browser opened the loopback app and confirmed:

- `Live stream`; three fleet cards; API telemetry updates, vehicle selection,
  current metrics and one threshold alert;
- no captured console/page errors;
- no horizontal overflow at 1280 px or 390 px widths;
- simulated browser-side socket closure showed `Disconnected · retrying` and recovered to `Live stream` with no page/console errors;
- desktop and mobile screenshots generated under `evidence/`;
- visual inspection found a clean dark-mode hierarchy and no overlap/clipping.

The visual review's ambiguity findings (one-sample history, energy interval and
coordinate labels) were addressed by an explicit collecting-samples caption,
"Cumulative energy / observed intervals", one timestamp for a one-point chart,
and labeled latitude/longitude.
