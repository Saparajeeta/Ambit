import requests
import uuid
import time
import os
import json
from dotenv import load_dotenv

load_dotenv(override=True)

def issue_mandate(api_base, agent_id, merchant_id):
    admin_token = os.environ.get("ADMIN_TOKEN", "super_secret_admin_token_123")
    req = {
        "agent_id": agent_id,
        "merchant_id": merchant_id,
        "allowed_categories": ["hardware", "software_subscription", "service", "banking"],
        "max_spend_inr": 500000,
        "expires_in_hours": 24
    }
    resp = requests.post(f"{api_base}/admin/mandates/issue", headers={"X-Admin-Token": admin_token}, json=req)
    if resp.status_code == 200:
        return resp.json()["mandate_id"]
    return ""

def run_replay():
    print("=== Running Deterministic Replay Demo ===")
    api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
    
    agent_id = f"replay_agent_{uuid.uuid4().hex[:8]}"
    print(f"Using Agent ID: {agent_id}")
    
    # Session 1: Merchant A
    session_1 = f"replay_a_{uuid.uuid4().hex[:8]}"
    print("\n--- Merchant A (Building Trust) ---")
    mandate_1 = issue_mandate(api_base, agent_id, "merchant_a")
    queries_1 = [
        "I need a POS device.",
        "Add a payroll subscription."
    ]
    for q in queries_1:
        print(f"User: {q}")
        try:
            resp = requests.post(f"{api_base}/chat", headers={"X-Merchant-Key": "sk_test_merchant_a"}, json={
                "query": q,
                "session_id": session_1,
                "merchant_id": "merchant_a",
                "actor_type": "ai_buyer",
                "agent_id": agent_id,
                "mandate_id": mandate_1,
                "mode": "replay"
            })
            resp.raise_for_status()
            data = resp.json()
            print(f"Agent: {data.get('agent_reply')}")
            print(f"Gating: {data.get('gating_reason')}")
        except Exception as e:
            print(f"API Error: {e}")
        time.sleep(1)
        
    # Session 2: Merchant B
    session_2 = f"replay_b_{uuid.uuid4().hex[:8]}"
    print("\n--- Merchant B (Using Portable Trust) ---")
    mandate_2 = issue_mandate(api_base, agent_id, "merchant_b")
    queries_2 = [
        "I want an API load testing service."
    ]
    for q in queries_2:
        print(f"User: {q}")
        try:
            resp = requests.post(f"{api_base}/chat", headers={"X-Merchant-Key": "sk_test_merchant_b"}, json={
                "query": q,
                "session_id": session_2,
                "merchant_id": "merchant_b",
                "actor_type": "ai_buyer",
                "agent_id": agent_id,
                "mandate_id": mandate_2,
                "mode": "replay"
            })
            resp.raise_for_status()
            data = resp.json()
            print(f"Agent: {data.get('agent_reply')}")
            print(f"Gating: {data.get('gating_reason')}")
        except Exception as e:
            print(f"API Error: {e}")
        time.sleep(1)

if __name__ == "__main__":
    run_replay()
