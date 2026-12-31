# B1 · Chat recovery
1. Sweep on startup and every minute. Keep the existing 5 min pending and 15 min running inactivity thresholds. Heartbeat claimed work every minute in a short separate transaction. No replay or new schema.
2. Commit the assistant answer only with a successful running → done transition. Persist incurred usage independently, at the cost of a short additional DB checkout per usage event.
3. Exercise real local PostgreSQL with synthetic providers, review and scan.

Risk map supplement to docs/testing-strategy.md (impact / likelihood, conservative, unconfirmed). Audit B1 and step 7 require integration tests for all rows.

|Failure|Risk|Source|
|---|---|---|
|Restart leaves conversation blocked|High / medium|B1 startup gap|
|Long generation falsely fails or late answer appears after failure|High / medium|B1 stale running and conditional write|
|Duplicate invocation repeats paid work or lost answer erases cost|High / medium|B1 accounting and no replay|
|Foreign account triggers work|High / low|AGENTS access control|
