# Implementation plan

1. Vertical TDD slices: ingestion/persistence; strict validation; ordering/idempotency;
   energy integration; alert/offline lifecycle; bounded history; WebSocket/security.
2. Three-device simulator with independent schedules and injectable faults.
3. Responsive local-only vanilla-JS dashboard with bounded canvas series.
4. Execute unit/API/WS tests plus real loopback integration and resource measurement.
5. Review secrets/security and commit source, tests, docs and actual evidence to main.

Constraints: no delegation, no public listeners, no changes to Hermes or running
applications. All project work and generated files stay in this benchmark directory.
Existing authenticated GitHub access is used only to publish the requested repo.
The current model identifies as solver; the underlying cx/gpt-6-sol mapping cannot
be verified or forced without session/model administration, which is out of scope.
