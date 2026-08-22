import uuid
import time
import requests
import os
from buyer_agent.buyer import AIBuyer
from dotenv import load_dotenv

load_dotenv()

def run_demo():
    print("=== Starting Autonomous AI Buyer Demo (Agent Passport) ===")
    
    agent_id = f"agent_{uuid.uuid4().hex[:8]}"
    print(f"\n[Identity] Provisioned new AI Agent Passport: {agent_id}")
    print("[Network Score] Baseline: 50.0")
    
    # -------------------------------------------------------------
    # Session 1: Build trust at Merchant A
    # -------------------------------------------------------------
    print("\n--- PHASE 1: Building Trust at Merchant A ---")
    session_a = f"ai_buyer_{uuid.uuid4().hex[:8]}"
    merchant_a = "merchant_a"
    
    buyer_a = AIBuyer(
        session_id=session_a,
        merchant_id=merchant_a,
        agent_id=agent_id,
        budget_inr=30000,
        goal_description="You need to procure exactly 1 POS device for a retail outlet."
    )
    
    buyer_a.run_negotiation_loop(max_turns=3)
    
    # -------------------------------------------------------------
    # Session 2: Portable Trust at Merchant B
    # -------------------------------------------------------------
    print("\n--- PHASE 2: Portable Trust at Merchant B ---")
    print(f"[Identity] Re-using Agent Passport: {agent_id}")
    print("Since this agent has a successful prior transaction on the Ambit network, its effective trust score at Merchant B will reflect its good behavior at Merchant A.")
    
    session_b = f"ai_buyer_{uuid.uuid4().hex[:8]}"
    merchant_b = "merchant_b"
    
    buyer_b = AIBuyer(
        session_id=session_b,
        merchant_id=merchant_b,
        agent_id=agent_id,
        budget_inr=5000,
        goal_description="You need to procure exactly 1 Soundbox."
    )
    
    buyer_b.run_negotiation_loop(max_turns=3)
    
    print("\n=== Demo Complete ===")
    print("Check the 'Agent Passport' tab in the Streamlit dashboard to see the network trust score and merchant-local identities!")

if __name__ == "__main__":
    run_demo()
