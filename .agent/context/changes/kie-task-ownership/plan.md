# KIE ownership · step 4
Use a durable owner registry before polling, authenticated record lookup and transactional row locks. Fail closed for pre-migration IDs. Scope limited to A1–A3 in the TeacherHelper audit.

| Failure | Impact | Likelihood | Evidence required |
|---|---|---|---|
| A1 someone imports another teacher's audio or loses a submitted ID before polling | High | Medium | PostgreSQL, owner, stranger, unknown and pending |
| A2 forged, expired or replayed webhook or arbitrary download | High | Medium | HTTP, HMAC boundaries, provider and redirect fakes |
| A3 duplicate or incomplete library files after concurrent delivery or interruption | High | Medium | concurrent PostgreSQL sessions and failing storage |

Provisional ratings per docs/testing-strategy.md and audit A1–A3. No reduction in depth.
