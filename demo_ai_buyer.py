import uuid
from buyer_agent.buyer import AIBuyer
from dotenv import load_dotenv

load_dotenv()

def run_demo():
    print("=== Starting Autonomous AI Buyer Demo ===")
    
    # We use Merchant B, which has a spend cap of 5000 and max 1 hardware item.
    # The AI Buyer will try to buy 2 POS devices.
    session_id = f"ai_buyer_{uuid.uuid4().hex[:8]}"
    merchant_id = "merchant_b"
    
    buyer = AIBuyer(
        session_id=session_id,
        merchant_id=merchant_id,
        budget_inr=45000,
        goal_description="You need to procure exactly 2 POS devices for a retail outlet."
    )
    
    print(f"Session ID: {session_id}")
    print(f"Target Merchant: {merchant_id}")
    print("Goal: Procure 2 POS devices.")
    print("---------------------------------------")
    
    buyer.run_negotiation_loop(max_turns=5)
    
    print("\n=== Demo Complete ===")
    print("Check the Streamlit dashboard to see the autonomous A2A interaction logged!")

if __name__ == "__main__":
    run_demo()
