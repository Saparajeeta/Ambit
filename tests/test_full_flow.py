import pytest
from fastapi.testclient import TestClient
import os
import sys
import hashlib
from unittest.mock import patch
import json

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from main import app
from audit.logger import init_db

client = TestClient(app)

@pytest.fixture(autouse=True)
def setup_test_db():
    init_db()

@patch("main.create_payment_link")
@patch("main.process_request")
@patch("main.get_merchant_config")
def test_full_flow_success(mock_get_config, mock_process, mock_create_payment_link):
    """
    Integration test verifying the success path: 
    catalog -> output validation -> mandate -> gating -> audit -> payment
    """
    mock_create_payment_link.return_value = (True, {"short_url": "https://pay.rzp.io/mock_link"}, "")
    mock_get_config.return_value = {
        "api_key_hash": hashlib.sha256(b"real_secret_key").hexdigest(),
        "spend_cap_floor_inr": 1000,
        "spend_cap_ceiling_inr": 50000,
        "escalation_floor_inr": 2000,
        "escalation_ceiling_inr": 100000,
        "max_hardware_items": 5,
        "network_trust_weight": 0.5,
        "network_trust_enabled": 1,
        "capability_restriction_enabled": 0
    }
    
    mock_process.return_value = {
        "reply_to_user": "I have added the POS terminal to your cart.",
        "cart_items": [{"sku": "rzp_pos_smart", "quantity": 1}],
        "intent": {"category": "hardware"}
    }
    
    import uuid
    session_id = f"integration_success_{uuid.uuid4().hex[:8]}"
    
    response = client.post("/chat", json={
        "query": "I need a smart POS terminal.",
        "session_id": session_id,
        "merchant_id": "merchant_a",
        "actor_type": "ai_buyer"
    }, headers={"X-Merchant-Key": "real_secret_key"})
    
    data = response.json()
    assert response.status_code == 200
    assert data["gating_passed"] is True, data["gating_reason"]
    assert data["payment_successful"] is True
    assert "pay.rzp.io" in data.get("payment_link_url", "") or data.get("payment_link_url")

@patch("main.process_request")
@patch("main.get_merchant_config")
def test_full_flow_blocked_invalid_sku(mock_get_config, mock_process):
    """
    Integration test verifying the blocked path:
    Invalid SKU provided by LLM should be blocked by gating layer.
    """
    mock_get_config.return_value = {
        "api_key_hash": hashlib.sha256(b"real_secret_key").hexdigest(),
        "spend_cap_floor_inr": 1000,
        "spend_cap_ceiling_inr": 50000,
        "escalation_floor_inr": 2000,
        "escalation_ceiling_inr": 100000,
        "max_hardware_items": 5,
        "network_trust_weight": 0.5,
        "network_trust_enabled": 1,
        "capability_restriction_enabled": 0
    }
    
    mock_process.return_value = {
        "reply_to_user": "I added the fake SKU.",
        "cart_items": [{"sku": "fake_invalid_sku", "quantity": 1}],
        "intent": {"category": "software"}
    }
    
    response = client.post("/chat", json={
        "query": "Add fake SKU",
        "session_id": "integration_blocked_1",
        "merchant_id": "merchant_a",
        "actor_type": "ai_buyer"
    }, headers={"X-Merchant-Key": "real_secret_key"})
    
    data = response.json()
    assert response.status_code == 200
    assert data["gating_passed"] is False
    assert data["payment_successful"] is False
    assert "fake_invalid_sku" in data["gating_reason"] or "Invalid" in data["gating_reason"]
