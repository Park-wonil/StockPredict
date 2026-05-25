# Live Trading Readiness Checklist

## Pre-Market Checklist

- Confirm Mac or host sleep prevention is active.
- Confirm launch agent or process supervisor is loaded.
- Confirm SQLite `PRAGMA integrity_check` returns `ok`.
- Confirm WAL size is below the configured checkpoint threshold.
- Confirm Slack test alert delivery succeeds and appears in the queue as delivered.
- Confirm KIS broker auth and WebSocket approval key are valid.
- Confirm broker event journal latest sequence is monotonic.
- Confirm runtime control plane mode is expected.
- Confirm feature flags are not emergency-disabled unexpectedly.
- Confirm backup snapshot was created before market open.

## Intraday Health Checks

- Check broker stream heartbeat age.
- Check WebSocket reconnect count in the last minute.
- Check replay cursor lag against latest journal sequence.
- Check order lifecycle validator for pending, partial, timeout, and terminal states.
- Check Slack queue for failed, pending, or escalated buy/sell alerts.
- Check telemetry lag.
- Check SQLite WAL growth and replay read latency.
- Check drift health and portfolio sync health.

## Post-Market Audit

- Run order lifecycle validation for all orders.
- Reconcile broker fills against replay journal and fills table.
- Verify no missing buy/sell Slack alerts.
- Run SQLite integrity check and passive WAL checkpoint.
- Create post-market snapshot backup.
- Run replay rebuild validation from the backup.
- Review operational audit hash-chain verification.

## Restart Procedure

- Enter `READ_ONLY` or `MAINTENANCE` mode before manual restart.
- Snapshot backup the database.
- Stop process through launchctl or the active supervisor.
- Start process and verify launch logs.
- Run restart recovery validator.
- Rebuild pending exposure from telemetry and broker open orders.
- Verify replay continuity and cursor monotonicity.
- Exit maintenance only after health gates are green.

## Broker Outage Procedure

- Enter `READ_ONLY`.
- Confirm broker disconnect in WebSocket monitor.
- Freeze new order submission at the operational layer.
- Continue replay and telemetry health sampling.
- After broker recovery, run broker reconciliation.
- Verify no duplicate fills and no missing fills.
- Record operator action in immutable audit.

## Emergency Shutdown Procedure

- Enter `MAINTENANCE`.
- Emergency-disable runtime feature flags.
- Snapshot backup database.
- Flush and escalate Slack alert queue.
- Stop launch agent or service process.
- Run SQLite integrity check after shutdown.
- Record operator, reason, and rollback lineage in operational audit.

