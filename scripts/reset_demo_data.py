import os
import sys
import uuid
import datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from audit.logger import get_connection, archive_and_reset_db

def seed_demo_data():
    archive_and_reset_db()
    
    conn = get_connection()
    cursor = conn.cursor()
    
    # Insert some plausible Agent Passport identities
    now = datetime.datetime.utcnow().isoformat()
    
    agents = [
        ("procurement_bot_alpha", "merchant_a", 70.0, 15, 15, 0, 0, now, now),
        ("buyer_agent_v1", "merchant_a", 65.0, 10, 9, 1, 0, now, now),
        ("retail_partner_agent", "merchant_a", 85.0, 40, 40, 0, 0, now, now),
        ("untrusted_scraper", "merchant_a", 22.0, 5, 0, 5, 0, now, now)
    ]
    
    for agent in agents:
        # agent_identities table
        cursor.execute('''
            INSERT OR REPLACE INTO agent_identities (agent_id, merchant_id, local_trust_score, local_transaction_count, first_seen_at, last_updated)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (agent[0], agent[1], agent[2], agent[3], agent[7], agent[8]))
        
        # agent_passport table
        cursor.execute('''
            INSERT OR REPLACE INTO agent_passport (agent_id, network_trust_score, total_transactions, clean_transactions, blocked_attempts, flagged_attempts, first_seen_at, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (agent[0], agent[2], agent[3], agent[4], agent[5], agent[6], agent[7], agent[8]))
    
    conn.commit()
    conn.close()
    print("Database reset and seeded with realistic demo agents.")

if __name__ == "__main__":
    seed_demo_data()
