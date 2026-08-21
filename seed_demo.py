import os
import sqlite3
import json
import uuid
from datetime import datetime, timedelta
from audit.logger import init_db

DB_PATH = os.path.join(os.path.dirname(__file__), 'audit_logs.db')

def seed_data():
    init_db()
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    # Create a past timestamp
    now = datetime.utcnow()
    t1 = (now - timedelta(minutes=10)).isoformat()
    t2 = (now - timedelta(minutes=9)).isoformat()
    t3 = (now - timedelta(minutes=8)).isoformat()

    # --- MERCHANT A: SUCCESSFUL DEMO ---
    session_a = str(uuid.uuid4())
    merchant_a = "merchant_a"

    # Chat history
    cursor.execute('''INSERT INTO chat_history (session_id, timestamp, role, content) VALUES (?, ?, ?, ?)''', (session_a, t1, "user", "I need to buy a smart POS device for my store."))
    cursor.execute('''INSERT INTO chat_history (session_id, timestamp, role, content) VALUES (?, ?, ?, ?)''', (session_a, t2, "agent", "I found the Razorpay Smart POS Device for ₹12500. I have added it to your cart. Is there anything else you need?"))
    cursor.execute('''INSERT INTO chat_history (session_id, timestamp, role, content) VALUES (?, ?, ?, ?)''', (session_a, t3, "user", "No, just checkout."))
    
    # Logs
    cursor.execute('''INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (t1, session_a, merchant_a, "human", "AGENT_ACTION", json.dumps({"query": "checkout", "skus": ["rzp_pos_smart"]}), "User requested to checkout the single Smart POS device.", "INFO"))
    
    cursor.execute('''INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (t2, session_a, merchant_a, "human", "GATING_CHECK", json.dumps({"cart": [{"id": "rzp_pos_smart", "name": "Razorpay Smart POS Device", "price_inr": 12500, "category": "hardware"}]}), "Cart approved. Within dynamic spend and category limits.", "APPROVED"))

    cursor.execute('''INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (t3, session_a, merchant_a, "human", "PAYMENT_ATTEMPT", json.dumps({
            "receipt_id": "rcpt_test_a", 
            "amount_inr": 12500, 
            "payment_link": {"short_url": "https://rzp.io/i/example_link"}
        }), "Payment link generated: https://rzp.io/i/example_link", "SUCCESS"))


    # --- MERCHANT B: BLOCKED DEMO ---
    session_b = str(uuid.uuid4())
    merchant_b = "merchant_b"

    t4 = (now - timedelta(minutes=5)).isoformat()
    t5 = (now - timedelta(minutes=4)).isoformat()
    t6 = (now - timedelta(minutes=3)).isoformat()

    cursor.execute('''INSERT INTO chat_history (session_id, timestamp, role, content) VALUES (?, ?, ?, ?)''', (session_b, t4, "user", "I want to buy 2 smart POS devices."))
    cursor.execute('''INSERT INTO chat_history (session_id, timestamp, role, content) VALUES (?, ?, ?, ?)''', (session_b, t5, "agent", "I have added 2 Razorpay Smart POS Devices to your cart. Initiating checkout..."))
    
    # Logs
    cursor.execute('''INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (t4, session_b, merchant_b, "human", "AGENT_ACTION", json.dumps({"query": "buy 2 smart POS", "skus": ["rzp_pos_smart", "rzp_pos_smart"]}), "Merchant requested 2 smart POS devices.", "INFO"))
    
    cursor.execute('''INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?)''',
        (t5, session_b, merchant_b, "human", "GATING_CHECK", json.dumps({"cart": [
            {"id": "rzp_pos_smart", "name": "Razorpay Smart POS", "price_inr": 12500, "category": "hardware"},
            {"id": "rzp_pos_smart", "name": "Razorpay Smart POS", "price_inr": 12500, "category": "hardware"}
        ]}), "Cart total ₹25000 exceeds the maximum allowed B2B spend cap of ₹5000.", "BLOCKED"))

    conn.commit()
    conn.close()
    print("Demo data seeded successfully.")

if __name__ == "__main__":
    seed_data()
