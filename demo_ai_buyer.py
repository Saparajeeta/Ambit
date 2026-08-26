import uuid
import time
import requests
import os
from buyer_agent.buyer import AIBuyer
from dotenv import load_dotenv

load_dotenv()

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

def run_demo():
    print("=== Starting Autonomous AI Buyer Demo (Agent Passport) ===")
    api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
    
    agent_id = f"agent_{uuid.uuid4().hex[:8]}"
    print(f"\n[Identity] Provisioned new AI Agent Passport: {agent_id}")
    print("[Network Score] Baseline: 50.0")
    
    # -------------------------------------------------------------
    # Session 1: Build trust at Merchant A
    # -------------------------------------------------------------
    print("\n--- SCENARIO 1: Local Trust Acquisition at Merchant A ---")
    session_a = f"ai_buyer_{uuid.uuid4().hex[:8]}"
    merchant_a = "merchant_a"
    
    mandate_a = issue_mandate(api_base, agent_id, merchant_a)
    print(f"[Mandate] Admin issued Signed Mandate: {mandate_a}")
    
    buyer_a = AIBuyer(
        session_id=session_a,
        merchant_id=merchant_a,
        agent_id=agent_id,
        mandate_id=mandate_a,
        budget_inr=30000,
        goal_description="You need to procure exactly 1 POS device for a retail outlet."
    )
    
    buyer_a.run_negotiation_loop(max_turns=3)
    
    # -------------------------------------------------------------
    # Session 2: Portable Trust at Merchant B
    # -------------------------------------------------------------
    print("\n--- SCENARIO 2: Network Trust Portability at Merchant B ---")
    print(f"[Identity] Re-using Agent Passport: {agent_id}")
    print("Since this agent has a successful prior transaction on the Ambit network, its effective trust score at Merchant B will reflect its good behavior at Merchant A.")
    
    session_b = f"ai_buyer_{uuid.uuid4().hex[:8]}"
    merchant_b = "merchant_b"
    
    mandate_b = issue_mandate(api_base, agent_id, merchant_b)
    print(f"[Mandate] Admin issued Signed Mandate: {mandate_b}")
    
    buyer_b = AIBuyer(
        session_id=session_b,
        merchant_id=merchant_b,
        agent_id=agent_id,
        mandate_id=mandate_b,
        budget_inr=5000,
        goal_description="You need to procure exactly 1 Soundbox."
    )
    
    buyer_b.run_negotiation_loop(max_turns=3)
    
    print("\n=== Demo Complete ===")
    print("Check the 'Agent Passport' tab in the Streamlit dashboard to see the network trust score and merchant-local identities!")

if __name__ == "__main__":
    run_demo()
