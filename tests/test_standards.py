import pytest
import os
import json
import uuid
import hmac
import hashlib
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from main import app
from audit.logger import get_connection

client = TestClient(app)

# Helper to setup DB and get admin token
@pytest.fixture(autouse=True)
def setup_db():
    # DB is initialized by main.py
    os.environ["MANDATE_SECRET_KEY"] = "test_mandate_secret"
    os.environ["ADMIN_TOKEN"] = "test_admin"
    os.environ["RAZORPAY_WEBHOOK_SECRET"] = "test_webhook"
    
    # We need merchant config populated
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM agent_mandates")
    cursor.execute("DELETE FROM transaction_tokens")
    conn.commit()
    conn.close()
    yield
    
def test_issue_and_verify_mandate():
    # Issue mandate
    req = {
        "agent_id": "test_agent_1",
        "merchant_id": "merchant_a",
        "allowed_categories": ["hardware"],
        "max_spend_inr": 10000,
        "expires_in_hours": 24
    }
    res = client.post("/admin/mandates/issue", json=req, headers={"X-Admin-Token": "test_admin"})
    assert res.status_code == 200
    data = res.json()
    mandate_id = data["mandate_id"]
    signature = data["signature"]
    
    # Check DB
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM agent_mandates WHERE mandate_id = ?", (mandate_id,))
    row = cursor.fetchone()
    conn.close()
    assert row is not None
    assert row["signature"] == signature
    
    # Verify mandate logic directly using verify_agent_mandate
    from main import verify_agent_mandate
    
    # Valid cart
    valid_cart = [{"category": "hardware", "price_inr": 5000}]
    passed, reason = verify_agent_mandate("test_agent_1", "merchant_a", mandate_id, valid_cart)
    assert passed is True
    
    # Spend exceeded
    invalid_cart_spend = [{"category": "hardware", "price_inr": 15000}]
    passed, reason = verify_agent_mandate("test_agent_1", "merchant_a", mandate_id, invalid_cart_spend)
    assert passed is False
    assert "exceeds mandate max spend" in reason
    
    # Category violation
    invalid_cart_cat = [{"category": "software", "price_inr": 1000}]
    passed, reason = verify_agent_mandate("test_agent_1", "merchant_a", mandate_id, invalid_cart_cat)
    assert passed is False
    assert "unallowed category" in reason

def test_idempotency_safe_transaction_tokens():
    # Test that get_or_create_transaction_token is idempotency-safe
    from main import get_or_create_transaction_token
    
    session_id = f"test_session_{uuid.uuid4().hex}"
    cart_hash = "fake_cart_hash_123"
    merchant_id = "merchant_a"
    amount = 5000
    
    # First call: mints a new token
    token1 = get_or_create_transaction_token(session_id, cart_hash, merchant_id, amount)
    assert token1 is not None
    
    # Second call (immediate retry): should return the SAME token
    token2 = get_or_create_transaction_token(session_id, cart_hash, merchant_id, amount)
    assert token1 == token2, "Failed to reuse token; idempotency is broken!"
    
    # Mark token as used
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE transaction_tokens SET used = 1 WHERE token_id = ?", (token1,))
    conn.commit()
    conn.close()
    
    # Third call (after use): should mint a NEW token because the old one is used
    token3 = get_or_create_transaction_token(session_id, cart_hash, merchant_id, amount)
    assert token3 != token1

def test_webhook_single_use_token():
    from main import get_or_create_transaction_token
    session_id = f"test_session_{uuid.uuid4().hex}"
    cart_hash = "webhook_test_hash"
    
    token = get_or_create_transaction_token(session_id, cart_hash, "merchant_a", 1000)
    
    # Simulate webhook
    payload = {
        "event": "payment_link.paid",
        "payload": {
            "payment_link": {
                "entity": {
                    "receipt": token
                }
            }
        }
    }
    
    body = json.dumps(payload).encode()
    secret = "test_webhook".encode()
    signature = hmac.new(secret, body, hashlib.sha256).hexdigest()
    
    res = client.post("/webhooks/razorpay", data=body,
                      headers={"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "evt_first"})
    assert res.status_code == 200
    
    # Razorpay re-delivers the SAME event (same x-razorpay-event-id): acknowledged, not an error.
    res_retry = client.post("/webhooks/razorpay", data=body,
                            headers={"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "evt_first"})
    assert res_retry.status_code == 200
    assert res_retry.json()["status"] == "duplicate"

    # A DIFFERENT event trying to consume the already-used single-use token is an attack/bug: rejected.
    res2 = client.post("/webhooks/razorpay", data=body,
                       headers={"X-Razorpay-Signature": signature, "X-Razorpay-Event-Id": "evt_second"})
    assert res2.status_code == 400
    assert "Transaction token already used" in res2.json()["detail"]

def test_agent_directory():
    # Insert a fake agent
    agent_id = "test_dir_agent"
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT OR REPLACE INTO agent_passport (agent_id, network_trust_score, total_transactions, clean_transactions, first_seen_at, last_updated)
        VALUES (?, 85.0, 10, 10, '2026-08-01', '2026-08-01')
    ''', (agent_id,))
    conn.commit()
    conn.close()
    
    # Reputation attached to a bare string is not "Verified": it needs a registered key.
    res = client.get(f"/directory/agent/{agent_id}")
    assert res.status_code == 200
    data = res.json()
    assert data["agent_id"] == agent_id
    assert data["verification_status"] == "Reputation only (no registered key)"
    assert data["network_trust_score"] == 85.0

    from identity.client import AgentSigner
    from identity.agents import register_agent_key
    register_agent_key(agent_id, AgentSigner.generate().public_key_b64)
    data = client.get(f"/directory/agent/{agent_id}").json()
    assert data["verification_status"] == "Verified"
    assert data["cryptographic_identity"] == "registered"
