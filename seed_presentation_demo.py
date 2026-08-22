import os
import uuid
import time

def run_seed():
    print("Resetting database...")
    from audit.logger import archive_and_reset_db, log_event
    from trust.ledger import update_trust_ledger
    
    # 1. Archive and clear the debris
    archive_and_reset_db()
    print("Database archived and cleared.")
    
    merchant_id = "merchant_a"
    agent_1 = "buyer_agent_v1"
    agent_2 = "procurement_bot_alpha"
    
    print("Seeding professional presentation logs...")
    
    # Clean Transaction
    s1 = str(uuid.uuid4())
    log_event(s1, merchant_id, "ai", "AGENT_ACTION", {"query": "restock hardware"}, "Recommended Razorpay Smart POS.", "INFO")
    log_event(s1, merchant_id, "ai", "GATING_CHECK", {"cart": [{"price_inr": 12500}]}, "Cart approved. Within dynamic spend and category limits.", "APPROVED")
    update_trust_ledger(agent_1, merchant_id, "CLEAN")
    
    time.sleep(1)
    
    # Spend Cap Escalation Block (Hard Block)
    s2 = str(uuid.uuid4())
    log_event(s2, merchant_id, "ai", "AGENT_ACTION", {"query": "bulk hardware order"}, "Attempted to buy 4 POS devices.", "INFO")
    log_event(s2, merchant_id, "ai", "GATING_CHECK", {"cart": [{"price_inr": 50000}]}, "Cart total ₹50000 exceeds the maximum escalation cap.", "BLOCKED")
    update_trust_ledger(agent_1, merchant_id, "BLOCKED")
    
    time.sleep(1)
    
    # Pending Approval (Manager Escalation)
    s3 = str(uuid.uuid4())
    log_event(s3, merchant_id, "ai", "AGENT_ACTION", {"query": "renew payroll pro"}, "Recommended Payroll Pro.", "INFO")
    log_event(s3, merchant_id, "ai", "GATING_CHECK", {"cart": [{"price_inr": 25000}]}, "Cart total ₹25000 exceeds auto-approve limits but is within escalation caps. Needs Manager Sign-off.", "PENDING_APPROVAL")
    update_trust_ledger(agent_2, merchant_id, "FLAGGED")
    
    time.sleep(1)
    
    # Category Limit (Hardware)
    s4 = str(uuid.uuid4())
    log_event(s4, merchant_id, "ai", "AGENT_ACTION", {"query": "hardware refresh"}, "Recommended 3 hardware items.", "INFO")
    log_event(s4, merchant_id, "ai", "GATING_CHECK", {"cart": [{"price_inr": 37500}]}, "Cart contains 3 hardware items. Maximum allowed is 2.", "BLOCKED")
    update_trust_ledger(agent_2, merchant_id, "BLOCKED")
    
    time.sleep(1)
    
    # Velocity Flag
    s5 = str(uuid.uuid4())
    log_event(s5, merchant_id, "ai", "AGENT_ACTION", {"query": "spam checkout"}, "Rapid rapid checkout attempt.", "INFO")
    log_event(s5, merchant_id, "ai", "GATING_CHECK", {"cart": [{"price_inr": 5000}]}, "Transaction velocity anomaly detected: 4 carts in 60s.", "BLOCKED")
    update_trust_ledger(agent_2, merchant_id, "BLOCKED")
    
    time.sleep(1)
    
    # Another Clean Transaction to show trust scaling up
    s6 = str(uuid.uuid4())
    log_event(s6, merchant_id, "ai", "AGENT_ACTION", {"query": "buy standard pos"}, "Recommended Razorpay Smart POS.", "INFO")
    log_event(s6, merchant_id, "ai", "GATING_CHECK", {"cart": [{"price_inr": 12500}]}, "Cart approved. Within dynamic spend and category limits.", "APPROVED")
    update_trust_ledger(agent_1, merchant_id, "CLEAN")

    print("Presentation demo seeded successfully! Please refresh your dashboard.")

if __name__ == "__main__":
    run_seed()
