# TeacherHelper — architecture (2.0.0, Neon pilot)

Production on `main` still runs on Supabase until the owner approves the switch; this branch documents 2.0.0.
Detailed, validated diagram: [neon-2.0.0.architecture.html](../architecture/neon-2.0.0.architecture.html).

```mermaid
flowchart LR
  T[Teacher] --> FE[React + Vite\nVercel]
  FE -->|Google sign-in, session JWT| NA[Neon Auth\nBetter Auth, Google only]
  FE -->|Bearer JWT| API[FastAPI\nRender]
  API -->|JWKS verify| NA
  API -->|SQL + pgvector| DB[Neon Postgres\npgvector + HNSW]
  API -->|S3 put/get, presign| OS[Neon Object Storage]
  API -->|delete user on erasure| NAPI[Neon API]
  API --> OR[OpenRouter\nchat + media models]
  API --> OE[OpenAI / OpenRouter\nembeddings]
  API --> EXT[KIE.ai, ElevenLabs, Tavily\noptional integrations]
```

The chat orchestrator invokes module tools for educational materials; uploaded content is chunked, embedded, and searched with pgvector in Postgres. Rate limits and jobs live in Postgres and in-process (no Redis or Qdrant).
