# Execution Service

Paper and live strategy deployment coordinator with frozen `Mandate` risk gates, 3-step lot clamping (`ClampEvent`), fail-closed `DataQuality`/`CircuitBreaker`, SHA-256 `SessionRecord` ledger, hedging `reconcile_positions` (`BookMismatch`), global `HALT` kill switch, and authenticated delta WebSocket quote streaming (Spec 003).

- **Port:** 8008
- **Database:** `execution_db`
