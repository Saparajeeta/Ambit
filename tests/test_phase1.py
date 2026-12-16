import pytest
import sys, os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from gating.limits import check_intent_drift, check_cart_limits

def test_intent_drift_detection():
    intent = {
        "category": "hardware",
        "purpose": "Need new POS devices",
        "max_amount": 10000,
        "currency": "INR",
        "quantity_constraint": "none"
    }
    
    # 1. No drift
    cart_items = [{"category": "hardware", "line_total": 5000}]
    drift, reason, risk = check_intent_drift(intent, cart_items, 5000)
    assert not drift
    assert risk == "LOW"
    
    # 2. Category drift
    cart_items = [{"category": "software_subscription", "line_total": 5000}]
    drift, reason, risk = check_intent_drift(intent, cart_items, 5000)
    assert drift
    assert risk == "MEDIUM"
    assert "Intent category was" in reason
    
    # 3. Amount drift (>10%)
    cart_items = [{"category": "hardware", "line_total": 12000}]
    drift, reason, risk = check_intent_drift(intent, cart_items, 12000)
    assert drift
    assert risk == "MEDIUM"
    assert "exceeds stated intent max amount" in reason

def test_risk_level_routing():
    # Mock config in DB is required, we use the test setup which has merchant_a
    from audit.logger import get_connection
    # Ensure velocity is low
    
    intent = {"category": "general", "max_amount": 50000}
    
    # LOW risk -> APPROVED
    cart_items = [{"category": "hardware", "line_total": 5000}]
    state, reason, trace = check_cart_limits(cart_items, "merchant_a", "test_sess_1", "agent_1", intent)
    assert state == "APPROVED"
    assert "[RISK] Assessed Level: LOW" in trace
    
    # HIGH risk -> BLOCKED (Defensive item limit > 50)
    large_cart = [{"category": "software", "line_total": 100}] * 51
    state, reason, trace = check_cart_limits(large_cart, "merchant_a", "test_sess_2", "agent_2", intent)
    assert state == "BLOCKED"
    assert "[RISK] Assessed Level: HIGH" in trace

def test_inventory_rejection():
    from fastapi.testclient import TestClient
    from main import app
    from unittest.mock import patch
    
    client = TestClient(app)
    
    # Mock the LLM to return a cart with qty 1000 (stock is 500)
    with patch("main.process_request") as mock_process:
        mock_process.return_value = {
            "reasoning": "Test",
            "intent": {"category": "hardware", "max_amount": 50000},
            "cart_items": [{"sku": "rzp_pos_smart", "quantity": 1000}],
            "reply_to_user": "Here you go."
        }
        
        resp = client.post("/chat", json={
            "query": "buy",
            "session_id": "test",
            "merchant_id": "merchant_a"
        }, headers={"X-Merchant-Key": "sk_test_merchant_a"})
        
        assert resp.status_code == 200
        assert resp.json()["gating_passed"] is False
        assert "exceeds available stock" in resp.json()["gating_reason"]

def test_capability_enforcement():
    from fastapi.testclient import TestClient
    from main import app
    from audit.logger import get_connection
    from unittest.mock import patch
    
    client = TestClient(app)
    
    # Enable capability restriction for merchant_a
    conn = get_connection()
    c = conn.cursor()
    c.execute("UPDATE merchant_config SET capability_restriction_enabled = 1 WHERE merchant_id = 'merchant_a'")
    # Insert an agent without CAN_PURCHASE
    c.execute("INSERT OR REPLACE INTO agent_passport (agent_id, capabilities, first_seen_at, last_updated) VALUES (?, ?, 'now', 'now')", ("restricted_agent", '["CAN_SEARCH"]'))
    # Insert an agent without capabilities record (should default to allow)
    c.execute("DELETE FROM agent_passport WHERE agent_id = 'default_agent'")
    conn.commit()
    conn.close()
    
    with patch("main.process_request") as mock_process, patch("checkout.service.mandates.resolve_mandate") as mock_mandate:
        mock_process.return_value = {
            "reasoning": "Test",
            "intent": {"category": "hardware", "max_amount": 50000},
            "cart_items": [{"sku": "rzp_pos_smart", "quantity": 1}],
            "reply_to_user": "Here you go."
        }
        mock_mandate.return_value = (True, "", "")
        
        # Test restricted agent
        resp1 = client.post("/chat", json={
            "query": "buy",
            "session_id": "test1",
            "merchant_id": "merchant_a",
            "agent_id": "restricted_agent"
        }, headers={"X-Merchant-Key": "sk_test_merchant_a"})
        
        assert resp1.status_code == 200
        assert resp1.json()["gating_passed"] is False
        assert "Agent capability CAN_PURCHASE is missing" in resp1.json()["gating_reason"]
        
        # Test default agent
        resp2 = client.post("/chat", json={
            "query": "buy",
            "session_id": "test2",
            "merchant_id": "merchant_a",
            "agent_id": "default_agent"
        }, headers={"X-Merchant-Key": "sk_test_merchant_a"})
        
        assert resp2.status_code == 200
        assert resp2.json()["gating_passed"] is True

def test_upsell_intent_drift():
    intent = {
        "category": "hardware",
        "purpose": "Need new POS devices",
        "max_amount": 10000,
        "currency": "INR",
        "quantity_constraint": "none"
    }
    # In upsell mode, an extra item shouldn't trigger category drift, and shouldn't trigger amount drift if primary item is under budget
    cart_items = [
        {"category": "hardware", "line_total": 5000},
        {"category": "software_subscription", "line_total": 8000}
    ]
    # Total spend is 13000, which is > 10000 * 1.10 (11000). But primary is 5000, so it shouldn't trigger amount drift either.
    drift, reason, risk = check_intent_drift(intent, cart_items, 13000, mode="upsell")
    assert not drift
    assert risk == "LOW"

def test_trust_first_transaction():
    from trust.ledger import update_trust_ledger, get_effective_trust_score
    from audit.logger import get_connection
    import uuid
    
    agent_id = f"test_agent_{uuid.uuid4().hex[:8]}"
    merchant_id = "merchant_a"
    
    # 1. First time score without any transactions
    score, trace = get_effective_trust_score(agent_id, merchant_id)
    assert score == 50.0
    assert any("No agent identity found" in t for t in trace)
    
    # 2. Add one clean transaction
    update_trust_ledger(agent_id, merchant_id, "CLEAN")
    score, trace = get_effective_trust_score(agent_id, merchant_id)
    assert score > 50.0 # Should get a success bonus
