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
    score = get_effective_trust_score(agent_id, "merchant_a")
    # For merchant A, weight is 0.5. Network + Local both start at 50, +2 = 52.
    # 52 * 0.5 + 52 * 0.5 = 52
    assert score == 52.0
    
    # FLAGGED subtracts 5 -> 47
    update_trust_ledger(agent_id, "merchant_a", "FLAGGED")
    score = get_effective_trust_score(agent_id, "merchant_a")
    assert score == 47.0
    
    # BLOCKED subtracts 15 -> 32
    update_trust_ledger(agent_id, "merchant_a", "BLOCKED")
    score = get_effective_trust_score(agent_id, "merchant_a")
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
    score = get_effective_trust_score(agent_id, "merchant_a")
    assert score == 70.0
