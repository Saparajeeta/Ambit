import pytest
import os
import sys
import json

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from audit.logger import init_db, log_event, verify_audit_integrity, check_idempotency, purge_customer_pii, get_connection

@pytest.fixture(autouse=True)
def setup_db():
    init_db()

def test_idempotency():
    receipt_id = "rcpt_test_123"
    details = {"receipt_id": receipt_id, "payment_link": {"id": "plink_123"}}
    log_event("session_1", "merchant_a", "human", "PAYMENT_ATTEMPT", details, status="SUCCESS")
    
    result = check_idempotency(receipt_id)
    assert result.get("status") == "SUCCESS"
    assert result.get("payment_link", {}).get("id") == "plink_123"

def test_hash_chain_integrity():
    # Insert legitimate event
    log_event("session_2", "merchant_a", "human", "TEST", {}, status="INFO")
    
    # Verify it is intact
    res = verify_audit_integrity()
    assert res["intact"] is True
    
    # Tamper with the row
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE logs SET details = '{\"tampered\": true}' WHERE session_id = 'session_2'")
    conn.commit()
    conn.close()
    
    # Verify it detects the tampering
    res_tampered = verify_audit_integrity()
    assert res_tampered["intact"] is False
    assert res_tampered["broken_at_id"] is not None
    
    # Revert tampering so other tests pass
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE logs SET details = '{}' WHERE session_id = 'session_2'")
    conn.commit()
    conn.close()

def test_pii_purge_preserves_chain():
    # Insert event with PII
    details = {"payment_link": {"customer": {"name": "John", "email": "john@test.com"}}}
    log_event("session_3", "merchant_a", "human", "PII_TEST", details, status="INFO")
    
    res1 = verify_audit_integrity()
    assert res1["intact"] is True
    
    # Purge PII
    purge_customer_pii("session_3")
    
    # Chain must remain intact because hash is based on pii_hash, not the raw customer_pii field
    res2 = verify_audit_integrity()
    assert res2["intact"] is True
