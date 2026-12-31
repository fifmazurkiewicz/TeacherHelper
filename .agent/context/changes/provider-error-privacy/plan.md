# A5 · Provider error privacy
Step 6 only, audit A5, base eb46cfb. Preserve the polling schema and stale-job guidance. Use locally generated correlation IDs and a fixed Polish failure message. Diagnostics lose raw traceback details by design. No data migration.

Proposed impact / likelihood following docs/testing-strategy.md, pending owner confirmation.
- High / medium (A5). A hostile OpenRouter response, malformed success or transport exception discloses a private URL. Exercise adapter errors with synthetic payloads.
- High / medium (A5). An arbitrary exception escapes via logs, monitoring, job storage, incident, webhook or owner polling including historical records. Trace synthetic failures through all outputs with local doubles.
- Medium / medium (AGENTS.md). Monitoring outage hides a failed job. Verify persistence with and without a working reporter.
- High / medium (REV-001). HTTP client diagnostics log untrusted reason phrases and private URLs before mapping. Test with HTTPX MockTransport.
