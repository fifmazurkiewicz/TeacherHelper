# Step 9 · File processing
1. Bound multipart intake, KIE transport and expanded Office packages. Offload synchronous extraction and conversion with two shared worker slots. Preserve RAG semantics.
2. Journal uploads and exports before storage and queue deletion with metadata removal. Reconcile only committed intents, with row locks and idempotent retries.
3. Exercise synthetic requests, local PostgreSQL and storage failures. Review, document and hand off locally.

Risk supplement to docs/testing-strategy.md. Proposed ratings do not reduce coverage.

|Failure|Impact / likelihood|Source|
|---|---|---|
|Oversized or compressed input exhausts the single worker|High / medium|Audit B3, upload and audio limits|
|Rollback or uncertain commit loses an object or leaves private content behind|High / medium|Audit B4|
|Slow conversion blocks chat polling|Medium / medium|Audit C4, entrypoint.sh|
