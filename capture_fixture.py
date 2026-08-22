import requests
import uuid
import os
import json

def capture_fixture():
    api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
    
    agent_id = f"capture_agent_{uuid.uuid4().hex[:8]}"
    
    session_a = "replay_session_a"
    session_b = "replay_session_b"
    
    fixture = {
        session_a: [],
        session_b: []
    }
    
    print("Capturing Session A...")
    q1 = "I need a POS device."
    r1 = requests.post(f"{api_base}/chat", headers={"X-Merchant-Key": "sk_test_merchant_a"}, json={
        "query": q1, "session_id": session_a, "merchant_id": "merchant_a", "mode": "upsell"
    })
    data1 = r1.json()
    fixture[session_a].append({
        "reasoning": "Captured reasoning for POS",
        "cart_skus": [i["id"] for i in data1["cart_items"]],
        "reply_to_user": data1["agent_reply"]
    })
    
    q2 = "Add a soundbox as well."
    r2 = requests.post(f"{api_base}/chat", headers={"X-Merchant-Key": "sk_test_merchant_a"}, json={
        "query": q2, "session_id": session_a, "merchant_id": "merchant_a", "mode": "upsell"
    })
    data2 = r2.json()
    fixture[session_a].append({
        "reasoning": "Captured reasoning for Soundbox",
        "cart_skus": [i["id"] for i in data2["cart_items"]],
        "reply_to_user": data2["agent_reply"]
    })
    
    print("Capturing Session B...")
    q3 = "I want a Payroll Pro subscription."
    r3 = requests.post(f"{api_base}/chat", headers={"X-Merchant-Key": "sk_test_merchant_b"}, json={
        "query": q3, "session_id": session_b, "merchant_id": "merchant_b", "mode": "upsell"
    })
    data3 = r3.json()
    fixture[session_b].append({
        "reasoning": "Captured reasoning for Payroll",
        "cart_skus": [i["id"] for i in data3["cart_items"]],
        "reply_to_user": data3["agent_reply"]
    })
    
    os.makedirs("fixtures", exist_ok=True)
    with open("fixtures/replay_transcripts.json", "w") as f:
        json.dump(fixture, f, indent=4)
        
    print("Fixture captured and saved to fixtures/replay_transcripts.json")

if __name__ == "__main__":
    capture_fixture()
