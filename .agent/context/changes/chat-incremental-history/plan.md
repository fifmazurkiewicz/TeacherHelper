# C5/C8 · Incremental chat history
1. Optional keyset pagination for conversations and messages; responses without `limit` unchanged.
2. SPA sends only the new turn, fetches after the last saved id, pages older data.
3. Model context loads summary plus uncovered rows; no open transaction before provider waits; shared HTTP client.

Risk map supplement to docs/testing-strategy.md (impact / likelihood, proposed, unconfirmed by owner).

|Failure|Risk|Source|
|---|---|---|
|Another account reads messages through a cursor or page|High / low|AGENTS access control|
|Messages lost, duplicated or out of order after paging or a new turn|High / medium|C5|
|Old SPA with new API (or reverse) breaks during deploy|High / medium|separate Vercel and Render deploys|
|Summary skips or repeats part of the thread|Medium / medium|C5 summary continuity|
|DB connection held or ownership stale across a provider wait|Medium / medium|C8|

No migration. Embeddings and indexing are out of scope.
