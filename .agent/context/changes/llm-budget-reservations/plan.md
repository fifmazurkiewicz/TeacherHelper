# B2 · Monthly budget
1. Add an expand-only reservation table. Serialize admissions in short PostgreSQL transactions. Count settled spend and live holds in one snapshot for both UTC limits.
2. Guard each chat generation, summary, retry, media variant and matching direct generation endpoint. Settle independently of output. Preserve dry-run exclusion by using local simulation. Exclude RAG and unrelated API credits.
3. Exercise local PostgreSQL with synthetic providers, review and scan.

Risk supplement to docs/testing-strategy.md. Conservative unconfirmed impact / likelihood. All require integration coverage.

|Failure|Risk|Source|
|---|---|---|
|Concurrent chats or accounts spend the last allowance twice|High / medium|Audit B2, global and per-user settings|
|Failed or cancelled work blocks the next generation|High / medium|Step 8 release|
|Rollback loses cost, missing price bypasses limits or estimate replaces reported cost|High / medium|B1, B2 settlement|
|A caller evades billing through dry run, another endpoint or a second image|High / medium|AGENTS abuse, B2 image example|
|UTC rollover or unlimited account defeats the site cap|High / low|Monthly usage contract|
