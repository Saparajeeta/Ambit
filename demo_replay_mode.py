import requests
import uuid
import time
import os
import json

def run_replay():
    print("=== Running Deterministic Replay Demo ===")
    api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
    
    agent_id = f"replay_agent_{uuid.uuid4().hex[:8]}"
    print(f"Using Agent ID: {agent_id}")
    
    # Session 1: Merchant A
    session_1 = f"replay_a_{uuid.uuid4().hex[:8]}"
    print("\n--- Merchant A (Building Trust) ---")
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
