# Ambit — API & configuration reference

Everything the README leaves out. Interactive docs are also served at `http://localhost:8000/docs`.

## Endpoints

| Endpoint | Purpose |
|---|---|
| `POST /admin/agents/register` | Bind an agent id to an Ed25519 public key (1 key = 1 agent) |
| `POST /admin/agents/{id}/status` | Kill switch: `ACTIVE` / `SUSPENDED` / `REVOKED` |
| `POST /admin/mandates/issue` | Signed mandate with `max_spend_inr` per cart and optional `budget_inr` total |
| `POST /admin/mandates/{id}/revoke` | Revoke and release the unspent budget hold |
| `POST /webhooks/razorpay` | HMAC-verified, idempotent, order-independent lifecycle events (payment, refund, dispute) |
| `POST /payments/verify` | Razorpay Standard Checkout signature verification |
| `POST /admin/orders/{id}/refund` | Refund through Razorpay, with budget re-credit |
| `GET /admin/disputes/{order_or_payment_id}/evidence-pack` | Sealed evidence pack (JSON, or `?format=markdown` letter) |
| `POST /admin/evidence-pack/verify` | Detect any edit to a pack after sealing |
| `POST /admin/principals` | Create a buyer (returns their token once) |
| `GET/POST /principals/{id}/...` | Buyer API: `me`, `mandates`, `approvals`, `approvals/{id}/decide` (OTP), `freeze` / `unfreeze`, `mandates/{id}/revoke`, `notifications`, `activity` |
| `POST /admin/mandates/issue` | now takes `principal_id` and `policy` (`daily_cap_inr`, `max_txn_per_day`, `allowed_hours_ist`, `step_up_above_inr`) |
| `GET /.well-known/jwks.json` | Public key for receipt verification |
| `GET /orders/{id}/receipt`, `POST /receipts/verify` | Fetch (merchant/admin) and verify (public) a verifiable-intent receipt |
| `POST /admin/webhooks`, `POST /admin/outbox/flush`, `GET /admin/notifications` | Signed outbound merchant webhooks (`X-Ambit-Signature: t=..,v1=..`) with retry/backoff |
| `POST /admin/reconciliation/run` | Diff Razorpay's payments (live fetch or uploaded export) against Ambit; optional auto-heal |
| `GET /admin/insights` | Funnel, value, block reasons, dispute-rate alert, per-agent scorecard with recommended action |

**Ambit Guard (MCP)** — `python mcp_server.py` exposes `search_catalog`, `submit_cart`, `get_order_status`, `check_agent_standing`. Point agents here instead of handing them raw Razorpay payment tools. `AgentSigner.sign_tool_call` signs each call.

Older scripts (`demo_ai_buyer.py`, `demo_replay_mode.py`, `red_team_tests.py`, `eval/*`) call `/chat` with a bare `agent_id`; run the server with `AMBIT_AGENT_AUTH=permissive` for those. Production should stay on `enforce`.

Config switches: `AMBIT_SIMULATE_NOTIFICATIONS` (demo only: exposes the step-up OTP in the buyer feed), `AMBIT_AUTO_SUSPEND_LOST_DISPUTES` (default 2, 0 disables), `AMBIT_DISPUTE_RATE_ALERT` (default 0.01), `AMBIT_ATTESTATION_KEY_B64` (dedicated receipt-signing seed), `AMBIT_ALLOW_INSECURE_WEBHOOKS` (dev only), `AMBIT_AGENT_AUTH=enforce|permissive` (default `enforce`; `permissive` accepts unsigned legacy callers but flags them), `AMBIT_SIMULATE_PAYMENTS`, `AMBIT_CUMULATIVE_WINDOW_MIN` (default 60), `AMBIT_ADMIN_RPM`, `AMBIT_DB_PATH`, `AMBIT_ENABLE_HSTS` (set behind TLS only), `AMBIT_LOG_LEVEL` (default INFO).

Ops: `GET /health` returns `200 {"status":"ok","db":"ok"}` or `503` (no auth, no secrets) for uptime probes. `tools/load_smoke.py` is a small read-only load smoke test.
