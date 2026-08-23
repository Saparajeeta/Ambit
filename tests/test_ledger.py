import pytest
import os
import sys
import uuid

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from trust.ledger import update_trust_ledger, get_effective_trust_score, _clamp
from audit.logger import init_db

@pytest.fixture(autouse=True)
def setup_db():
    init_db()

def test_score_clamping():
    assert _clamp(105.0) == 100.0
    assert _clamp(-5.0) == 0.0
    assert _clamp(50.0) == 50.0

def test_trust_deltas():
    agent_id = f"test_agent_{uuid.uuid4().hex}"
    
    # Initial score should be 50. CLEAN adds 2.
    update_trust_ledger(agent_id, "merchant_a", "CLEAN")
    score, _ = get_effective_trust_score(agent_id, "merchant_a")
    # For merchant A, weight is 0.5. Network + Local both start at 50, +2 = 52.
    # 52 * 0.5 + 52 * 0.5 = 52
    assert score == 52.0
    
    # FLAGGED subtracts 5 -> 47
    update_trust_ledger(agent_id, "merchant_a", "FLAGGED")
    score, _ = get_effective_trust_score(agent_id, "merchant_a")
    assert score == 47.0
    
    # BLOCKED subtracts 15 -> 32
    update_trust_ledger(agent_id, "merchant_a", "BLOCKED")
    score, _ = get_effective_trust_score(agent_id, "merchant_a")
    assert score == 32.0

def test_trust_concurrency():
    import concurrent.futures
    agent_id = f"conc_agent_{uuid.uuid4().hex}"
    
    # baseline 50
    def update():
        update_trust_ledger(agent_id, "merchant_a", "CLEAN") # +2
        
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as executor:
        futures = [executor.submit(update) for _ in range(10)]
        concurrent.futures.wait(futures)
        
    # score should be 50 + (10 * 2) = 70
    score, _ = get_effective_trust_score(agent_id, "merchant_a")
    assert score == 70.0

def test_pending_approval_trust_reconciliation():
    from fastapi.testclient import TestClient
    from main import app
    import os
    client = TestClient(app)
    
    agent_id = f"test_pending_{uuid.uuid4().hex[:8]}"
    merchant_id = "merchant_a"
    session_id = f"sess_{uuid.uuid4().hex[:8]}"
    
    # Pre-condition: score is 50.0
    score_before, _ = get_effective_trust_score(agent_id, merchant_id)
    assert score_before == 50.0
    
    # Create pending approval
    from audit.logger import create_pending_approval
    approval_id = f"appr_{uuid.uuid4().hex[:12]}"
    create_pending_approval(approval_id, session_id, merchant_id, agent_id, [{"id": "sku1", "price_inr": 1000}], 1000)
    
    # Score should still be 50.0 (untouched during pending)
    score_pending, _ = get_effective_trust_score(agent_id, merchant_id)
    assert score_pending == 50.0
    
    # Admin approves
    admin_token = os.environ.get("ADMIN_TOKEN", "super_secret_admin_token_123")
    if not admin_token:
        # In case the env var isn't set in test env, use a placeholder
        os.environ["ADMIN_TOKEN"] = "test_token"
        admin_token = "test_token"
        
    resp = client.post(f"/admin/approve/{approval_id}", headers={"x-admin-token": admin_token})
    assert resp.status_code == 200
    
    # Score should now be 52.0 (CLEAN)
    score_after, _ = get_effective_trust_score(agent_id, merchant_id)
    assert score_after == 52.0
