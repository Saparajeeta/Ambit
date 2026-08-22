import os
import sqlite3
import json
import uuid
from datetime import datetime, timedelta
from audit.logger import init_db, log_event, log_chat_message

DB_PATH = os.path.join(os.path.dirname(__file__), 'audit_logs_v2.db')

def seed_data():
    init_db()

    # --- MERCHANT A: SUCCESSFUL DEMO ---
    session_a = str(uuid.uuid4())
    merchant_a = "merchant_a"

    # Chat history
    log_chat_message(session_a, "user", "I need to buy a smart POS device for my store.")
    log_chat_message(session_a, "agent", "I found the Razorpay Smart POS Device for ₹12500. I have added it to your cart. Is there anything else you need?")
    log_chat_message(session_a, "user", "No, just checkout.")
    
    # Logs
    log_event(session_id=session_a, merchant_id=merchant_a, actor_type="human", event_type="AGENT_ACTION", details={"query": "checkout", "skus": ["rzp_pos_smart"]}, reason="User requested to checkout the single Smart POS device.", status="INFO")
    
    log_event(session_id=session_a, merchant_id=merchant_a, actor_type="human", event_type="GATING_CHECK", details={"cart": [{"id": "rzp_pos_smart", "name": "Razorpay Smart POS Device", "price_inr": 12500, "category": "hardware"}]}, reason="Cart approved. Within dynamic spend and category limits.", status="APPROVED")

    payment_link_payload = {
        "short_url": "https://rzp.io/i/example_link",
        "customer": {
            "name": "Test Merchant Buyer",
            "email": "buyer@testmerchant.com",
            "contact": "+919876543210"
        }
    }

    log_event(session_id=session_a, merchant_id=merchant_a, actor_type="human", event_type="PAYMENT_ATTEMPT", details={
            "receipt_id": "rcpt_test_a", 
            "amount_inr": 12500, 
            "payment_link": payment_link_payload
        }, reason="Payment link generated: https://rzp.io/i/example_link", status="SUCCESS")

    # --- MERCHANT B: BLOCKED DEMO ---
    session_b = str(uuid.uuid4())
    merchant_b = "merchant_b"

    log_chat_message(session_b, "user", "I want to buy 2 smart POS devices.")
    log_chat_message(session_b, "agent", "I have added 2 Razorpay Smart POS Devices to your cart. Initiating checkout...")
    
    # Logs
    log_event(session_id=session_b, merchant_id=merchant_b, actor_type="human", event_type="AGENT_ACTION", details={"query": "buy 2 smart POS", "skus": ["rzp_pos_smart", "rzp_pos_smart"]}, reason="Merchant requested 2 smart POS devices.", status="INFO")
    
    log_event(session_id=session_b, merchant_id=merchant_b, actor_type="human", event_type="GATING_CHECK", details={"cart": [
            {"id": "rzp_pos_smart", "name": "Razorpay Smart POS", "price_inr": 12500, "category": "hardware"},
            {"id": "rzp_pos_smart", "name": "Razorpay Smart POS", "price_inr": 12500, "category": "hardware"}
        ]}, reason="Cart total ₹25000 exceeds the maximum allowed B2B spend cap of ₹5000.", status="BLOCKED")

    print("Demo data seeded successfully with hash chaining.")

if __name__ == "__main__":
    seed_data()
