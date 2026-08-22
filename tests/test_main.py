import pytest
from fastapi.testclient import TestClient
import os
import sys
import hashlib
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from main import app

client = TestClient(app)

def test_tenant_auth_rejection_missing_key():
    """Test that POST /chat fails without an X-Merchant-Key header."""
    response = client.post("/chat", json={
        "query": "hello",
        "merchant_id": "merchant_a"
    })
    assert response.status_code == 401
    assert "Missing X-Merchant-Key header" in response.json().get("detail", "")

def test_tenant_auth_rejection_invalid_key():
    """Test that POST /chat fails with an invalid X-Merchant-Key header."""
    # We use a mocked config so we don't depend on the real DB state.
    with patch("main.get_merchant_config") as mock_get_config:
        # Mock what the DB would return (a hash of the real key)
        mock_get_config.return_value = {
            "api_key_hash": hashlib.sha256(b"real_secret_key").hexdigest()
        }
        
        response = client.post("/chat", json={
            "query": "hello",
            "merchant_id": "merchant_a"
        }, headers={"X-Merchant-Key": "wrong_fake_key"})
        
        assert response.status_code == 401
        assert "Invalid Merchant Key" in response.json().get("detail", "")
