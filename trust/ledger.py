# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from datetime import datetime
from audit.logger import get_connection, get_merchant_config

def get_effective_trust_score(agent_id: str, merchant_id: str) -> float:
    """
    Calculates the effective trust score (0-100) for an agent at a specific merchant,
    combining their network-wide passport score and their merchant-local history.
    """
    conn = get_connection()
    cursor = conn.cursor()
    
    # Get network score
    cursor.execute("SELECT network_trust_score FROM agent_passport WHERE agent_id = ?", (agent_id,))
    network_row = cursor.fetchone()
    network_score = network_row["network_trust_score"] if network_row else 50.0
    
    # Get local score
    cursor.execute("SELECT local_trust_score FROM agent_identities WHERE agent_id = ? AND merchant_id = ?", (agent_id, merchant_id))
    local_row = cursor.fetchone()
    local_score = local_row["local_trust_score"] if local_row else 50.0
    
    conn.close()
    
    # Get merchant config for trust weights
    config = get_merchant_config(merchant_id)
    if not config:
        return local_score
        
    network_enabled = config.get("network_trust_enabled", True)
    weight = config.get("network_trust_weight", 0.5)
    
    if not network_enabled:
        return local_score
        
    return (network_score * weight) + (local_score * (1 - weight))

def _clamp(val: float) -> float:
    return max(0.0, min(100.0, val))

def update_trust_ledger(agent_id: str, merchant_id: str, event_outcome: str):
    """
    Updates the agent's trust scores.
    event_outcome should be 'CLEAN', 'BLOCKED', or 'FLAGGED'.
    """
    if event_outcome not in ["CLEAN", "BLOCKED", "FLAGGED"]:
        return
        
    # Delta logic
    delta = 0.0
    if event_outcome == "CLEAN":
        delta = 2.0  # Slow to build trust
    elif event_outcome == "FLAGGED":
        delta = -5.0 # Quick to lose trust
    elif event_outcome == "BLOCKED":
        delta = -15.0 # Very quick to lose trust
        
    now = datetime.utcnow().isoformat()
    
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        cursor.execute("BEGIN IMMEDIATE")
        
        # 1. Update Network Passport
        cursor.execute("SELECT * FROM agent_passport WHERE agent_id = ?", (agent_id,))
        passport = cursor.fetchone()
        
        if passport:
            new_score = _clamp(passport["network_trust_score"] + delta)
            clean = passport["clean_transactions"] + (1 if event_outcome == "CLEAN" else 0)
            blocked = passport["blocked_attempts"] + (1 if event_outcome == "BLOCKED" else 0)
            flagged = passport["flagged_attempts"] + (1 if event_outcome == "FLAGGED" else 0)
            total = passport["total_transactions"] + 1
            
            cursor.execute('''
                UPDATE agent_passport 
                SET network_trust_score = ?, total_transactions = ?, clean_transactions = ?, blocked_attempts = ?, flagged_attempts = ?, last_updated = ?
                WHERE agent_id = ?
            ''', (new_score, total, clean, blocked, flagged, now, agent_id))
        else:
            new_score = _clamp(50.0 + delta)
            clean = 1 if event_outcome == "CLEAN" else 0
            blocked = 1 if event_outcome == "BLOCKED" else 0
            flagged = 1 if event_outcome == "FLAGGED" else 0
            total = 1
            
            cursor.execute('''
                INSERT INTO agent_passport (agent_id, network_trust_score, total_transactions, clean_transactions, blocked_attempts, flagged_attempts, first_seen_at, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (agent_id, new_score, total, clean, blocked, flagged, now, now))
            
        # 2. Update Local Identity
        cursor.execute("SELECT * FROM agent_identities WHERE agent_id = ? AND merchant_id = ?", (agent_id, merchant_id))
        identity = cursor.fetchone()
        
        if identity:
            new_local_score = _clamp(identity["local_trust_score"] + delta)
            local_total = identity["local_transaction_count"] + 1
            
            cursor.execute('''
                UPDATE agent_identities 
                SET local_trust_score = ?, local_transaction_count = ?, last_updated = ?
                WHERE agent_id = ? AND merchant_id = ?
            ''', (new_local_score, local_total, now, agent_id, merchant_id))
        else:
            new_local_score = _clamp(50.0 + delta)
            local_total = 1
            
            cursor.execute('''
                INSERT INTO agent_identities (agent_id, merchant_id, local_trust_score, local_transaction_count, first_seen_at, last_updated)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (agent_id, merchant_id, new_local_score, local_total, now, now))
            
        conn.commit()
    except Exception as e:
        conn.rollback()
        raise e
    finally:
        conn.close()
