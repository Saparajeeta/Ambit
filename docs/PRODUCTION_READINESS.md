# Production-readiness audit

> **Verdict: Ambit is a well-tested, security-minded prototype. It is *not* production-ready.**
> The application logic is hardened. The *operating* layer is not built: backups, monitoring, TLS, staging, legal text, a real database.
> This page audits the repo against the common "before you ship" checklist, with evidence, and does not claim items that are not done.

**Legend:** ✅ Done (evidence given) · 🟡 Partial · ⛔ Not done (needs infra or a decision, not just code) · ➖ N/A (the feature does not exist in Ambit)

Audit date: 2026-12-16. Tooling: `pytest` (148 tests), `pip-audit`, `bandit`, a live API smoke run, and Streamlit `AppTest` rendering of all 9 dashboard pages.

## Scorecard

| | Count |
|---|---|
| ✅ Done | 13 |
| 🟡 Partial | 17 |
| ⛔ Not done | 13 |
| ➖ N/A | 6 |

## Security and payments (1–19)

| # | Item | Status | Evidence / gap |
|---|---|---|---|
| 1 | Authentication | ✅ | Agents sign every request with Ed25519 (nonce + timestamp + body hash, replay-protected). Merchants use per-tenant API keys stored as SHA-256 hashes. Buyers use hashed bearer tokens. Admin uses `ADMIN_TOKEN`. Tests: `test_identity.py`, `test_main.py`. **Gap:** admin is one static shared token (no SSO/MFA, no rotation tooling). |
| 2 | Authorization | ✅ | Merchant keys are checked against the requested `merchant_id`; mandates bind an agent to one merchant, categories and a budget; buyer tokens are scoped to their own principal. Rejection paths are tested (`test_main.py`, `test_buyer_controls.py`); a dedicated cross-tenant matrix test is **not** present yet. |
| 3 | RBAC | 🟡 | Four roles (admin, merchant, buyer principal, agent) with distinct credentials. No finer roles (e.g. read-only admin, per-operator accounts). |
| 4 | API security | 🟡 | Added this pass: `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Cache-Control: no-store` on every response; opt-in HSTS (`AMBIT_ENABLE_HSTS`); 5xx responses no longer echo exception text. Existing: admin brute-force rate limit, idempotency keys. **Gap:** no WAF, no per-key quotas, no request-size limit at the server edge. |
| 5 | Input validation | ✅ | Pydantic models on all bodies. Added this pass: `/chat` `query` 1–2000 chars, `actor_type` restricted to `human / ai_buyer / mcp_agent`, bounded ID lengths (422 otherwise). LLM output is re-validated by deterministic code before it can touch money. |
| 6 | SQL injection | ✅ | All values are bound `?` parameters. `bandit` dynamic-SQL findings were reviewed: they only interpolate lists of `?` placeholders. Not fuzzed. |
| 7 | XSS | ✅ | **Found and fixed this pass:** the dashboard rendered chat text and the payment URL into HTML with `unsafe_allow_html`. Now `html.escape`d; payment links are restricted to `http(s)`. Verified by rendering `<script>` / `<img onerror>` payloads through Streamlit `AppTest`, which showed them escaped. The API returns JSON only (plus one escaped simulation page). |
| 8 | CSRF | ➖ | No cookies or browser sessions; every credential is a custom header, which browsers will not attach cross-site. CORS `allow_credentials` set to `False` this pass to make that explicit. |
| 9 | CORS | ✅ | One allowed origin (`FRONTEND_URL`), credentials off. **Gap:** methods and headers are still `*`. |
| 10 | Rate limiting | 🟡 | Per-session / per-IP limits on `/chat`, per-IP on admin. **Gap:** in-process memory. This is wrong with more than one worker and resets on restart. Needs Redis or a gateway for production. `request.client.host` is the proxy IP behind a reverse proxy unless `--proxy-headers` is configured. |
| 11 | Secret management | 🟡 | Secrets come from env vars. `.env` is git-ignored. The app refuses to boot without `ADMIN_TOKEN`, `MANDATE_SECRET_KEY` and `RAZORPAY_WEBHOOK_SECRET`, and refuses non-`rzp_test_` keys. Log redaction extended this pass (admin token, mandate key, attestation key). **Gap:** no secret manager or rotation. Demo merchant keys (`sk_test_merchant_a/b`) are seeded for local use and must never be used on a real deployment. |
| 12 | Environment variables | ✅ | `.env.example` documents them; full list of switches in `docs/API.md`; fail-fast on missing required ones. |
| 13 | DB permissions | ⛔ | SQLite single file: no roles or users. Protection is filesystem permissions only. |
| 14 | Encryption | 🟡 | In transit: only if you put TLS in front (see 36). At rest: **not encrypted**. Receipts and evidence packs are signed/HMAC-sealed (integrity, not secrecy). Customer PII in the audit log is stored in a separate column so it can be erased without breaking the hash chain. |
| 15 | Session management | ➖ | Stateless header-token auth; no user sessions. |
| 16 | Password hashing | ➖ | No passwords exist. API keys and buyer tokens are high-entropy secrets stored as SHA-256 (appropriate for random tokens, *not* for human passwords). If user accounts are added, use argon2/bcrypt. |
| 17 | Dependency scanning | 🟡 | Ran `pip-audit`. **Bumped** `fastapi`, `starlette`, `streamlit`, `requests`, `python-dotenv`, `httpx`, `pytest` to fixed versions (full suite passes on them; resolves on Python 3.10 and 3.11). **Still flagged and deliberately accepted:** `chromadb 0.5.3`, `sentence-transformers 3.0.1`, `pyarrow 19` (the fix needs NumPy 2, which chromadb 0.5.3 blocks), `setuptools <81` (razorpay needs `pkg_resources`), and transitive `pillow` / `filelock` / `transformers` / `orjson`. No Dependabot or scheduled scan in CI yet. |
| 18 | Payment verification | ✅ | Payments are fail-closed. Checkout signatures verified with HMAC. Order amounts come from server-side catalog price, never from the model. Server-driven state machine. Simulation only when `AMBIT_SIMULATE_PAYMENTS=true`. Test keys only. Live Razorpay calls are **untested** (test mode only). |
| 19 | Webhook security | ✅ | HMAC-SHA256 on the raw body, constant-time compare, dedupe by event id, monotonic state machine tolerant of out-of-order delivery. Outbound merchant webhooks are signed, retried with backoff, and SSRF-guarded. |

## Reliability, frontend and performance (20–32)

| # | Item | Status | Evidence / gap |
|---|---|---|---|
| 20 | Error handling | ✅ | Global handler returns a structured `{error, code, message}`; 5xx detail is now logged server-side and hidden from clients; payments, notifications and the circuit breaker fail closed or degrade explicitly. |
| 21 | Mobile responsiveness | ⛔ | Streamlit's default responsive layout only. Not tested on devices. |
| 22 | Cross-browser | ⛔ | Not tested (no browser in the audit environment). |
| 23 | Loading and empty states | 🟡 | One spinner (the chat call) and several empty-state messages; not audited screen by screen. All 9 pages render without exceptions against a live API. |
| 24 | Form validation | 🟡 | Server-side validation is strong (see 5). Client-side checks in the dashboard are minimal. |
| 25 | Accessibility | ⛔ | Not audited (no contrast, keyboard or screen-reader testing). |
| 26 | Code optimisation | 🟡 | Added indexes (see 30). Known: the Chroma embedding model is loaded per query, and `utcnow()` is deprecated. |
| 27 | Image optimisation | ➖ | No image assets are served by the app (docs GIFs/PNGs live only in the repo). |
| 28 | Lazy loading | ➖ | Not a content website. |
| 29 | Caching | ⛔ | No application cache (responses are `no-store` by design for money paths). Could cache catalog/RAG reads. |
| 30 | DB indexing | ✅ | **Found and fixed this pass:** `logs` had no index on its most-queried columns. Added `logs(merchant_id,event_type,status)`, `logs(session_id,event_type)`, `webhook_events(order_id)`, `chat_history(session_id)`; orders/agents/notifications were already indexed. Remaining: `LIKE '%receipt%'` scan in `audit/logger.py` (receipt lookup) is not indexable. |
| 31 | Pagination | 🟡 | List endpoints cap results with `limit` (max 200). No offset/cursor. |
| 32 | SEO | ➖ | Internal dashboard + API; nothing to index. |

## Testing (33–37)

| # | Item | Status | Evidence / gap |
|---|---|---|---|
| 33 | Unit testing | ✅ | 148 tests, run on every push (GitHub Actions, Python 3.11) and also passing under three timezones. |
| 34 | Integration testing | ✅ | `test_full_flow.py`, `test_lifecycle.py` drive the real FastAPI app + SQLite end to end with signed webhooks. `demo_agent_lifecycle.py` runs in CI. |
| 35 | E2E testing | 🟡 | API-level E2E yes. **No browser E2E** for the Streamlit UI (only `AppTest` smoke checks run manually). |
| 36 | Load testing | 🟡 | Added `tools/load_smoke.py`. Local, 1 uvicorn worker, 16 threads, 0 errors: `/health` ≈ 1,100 req/s (p95 27 ms); `/merchant/…/readiness` ≈ 1,150 req/s (p95 26 ms); `/admin/insights` ≈ 490 req/s (p95 40 ms). This is a regression smoke test, **not** a capacity test: `/chat` (LLM-bound) and the payment path were not load-tested, and it was not run against production-like hardware. |
| 37 | Security testing | 🟡 | `red_team_tests.py` (prompt-injection and cart-splitting attacks, one real bypass found and fixed), `bandit`, `pip-audit`. No third-party pentest, fuzzing or DAST. |

## Operations and legal (38–49)

| # | Item | Status | Evidence / gap |
|---|---|---|---|
| 38 | DB backups | ⛔ | None. SQLite is in WAL mode. Back up with `sqlite3 audit_logs.db ".backup backup.db"` on a schedule. Nothing runs it. |
| 39 | Error logging | 🟡 | Standard `logging` (stdout) replaced `print`; secrets are redacted; every business event is in the hash-chained audit log. **No** aggregation (Sentry/ELK), alerting, or log retention. |
| 40 | Uptime monitoring | 🟡 | `GET /health` (200 / 503 DB check) added this pass for a probe to hit. **No monitor is configured.** |
| 41 | Performance monitoring | ⛔ | No metrics endpoint, tracing or APM. |
| 42 | Privacy policy | ⛔ | No legal text. Needs a lawyer and depends on where this runs and whose data it holds (India's DPDP Act applies to real customers). |
| 43 | Terms of service | ⛔ | None. Same as above. |
| 44 | Account deletion | 🟡 | No self-serve accounts. Admin erasure of a session's customer PII exists (`purge_customer_pii`), designed to keep the audit chain verifiable. Principals, mandates and orders are not deletable via API. |
| 45 | HTTPS | ⛔ | The app serves plain HTTP. Terminate TLS at a reverse proxy (Caddy / nginx / a cloud LB) and set `AMBIT_ENABLE_HSTS=true`. |
| 46 | CI/CD | 🟡 | CI: tests + demo + offline eval on every push/PR. **No CD:** nothing deploys. No dependency-scan or lint job yet. |
| 47 | Staging | ⛔ | None. A single local environment. |
| 48 | Rollback | ⛔ | No deploy pipeline to roll back. DB schema changes are additive (`ALTER TABLE … ADD COLUMN`) which makes code rollback safer, but there is no versioned migration tool. |
| 49 | Disaster recovery | ⛔ | No plan, no restore drill, single-file DB on one machine. |

> **Coverage note:** the checklist message said 50 items. The 49 rows here are every item I have on record from it. If one is missing, tell me and I will add it.

## What would have to happen before real money

1. **Database:** move from SQLite to managed Postgres (roles, PITR backups, concurrent writers), with a migration tool.
2. **Edge:** TLS, a reverse proxy with real client-IP handling, and a Redis/gateway rate limiter.
3. **Identity for humans:** per-operator admin accounts with SSO + MFA instead of one static token; token rotation.
4. **Secrets:** a secret manager; remove the seeded demo merchant keys; rotate anything ever pasted anywhere.
5. **Observability:** Sentry/OpenTelemetry, uptime probe on `/health`, alerts on webhook failures, reconciliation drift and circuit-breaker trips.
6. **Pipeline:** staging environment, automated deploy and rollback, Dependabot + `pip-audit` in CI.
7. **Compliance:** privacy policy, ToS, DPDP/PCI scoping (Ambit never touches card data, since Razorpay does, which keeps PCI scope small), a lawyer.
8. **Live-mode validation:** everything here ran against Razorpay *test mode* and simulation only.
9. **Frontend:** accessibility + cross-browser + mobile pass, or replace the Streamlit admin UI with a hardened app.

## Reproduce this audit

```bash
pip install -r requirements.txt
pytest tests -q                                    # 148 tests
pip install pip-audit bandit
pip-audit -r requirements.txt                      # transitive advisories listed in item 17
bandit -r . -x ./tests -ll
python main.py &                                   # then:
python tools/load_smoke.py --workers 16 --requests 400
curl -i localhost:8000/health
```
