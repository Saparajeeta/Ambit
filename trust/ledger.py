# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

from datetime import datetime
from typing import Tuple, List
from audit.logger import get_connection, get_merchant_config

def get_effective_trust_score(agent_id: str, merchant_id: str) -> Tuple[float, List[str]]:
    """
    Calculates the effective trust score (0-100) for an agent at a specific merchant.
    
    Trust Engine Formula:
    Score = 50 + min(success_rate_weighted, 40) - penalty_weighted

    where:
    - success_rate_weighted = (clean_transactions / total_transactions) * min(total_transactions, 20) * 2
    - penalty_weighted = (blocked_attempts * 15 + flagged_attempts * 5) * recency_factor
    - recency_factor = max(0.5, 1.0 - days_since_last_violation * 0.1)
    
    Decay Explanation: 
    The recency factor implements a linear decay over 5 days (0.1 per day), flooring at 0.5.
    Older violations count for half as much as recent violations.
    
    Returns:
        (float, List[str]): The calculated score bounded between 0 and 100, and a trace breakdown.
    """
    trace = []
    conn = get_connection()
    cursor = conn.cursor()
    
    # 1. Get Network Passport
    cursor.execute("SELECT * FROM agent_passport WHERE agent_id = ?", (agent_id,))
    network_row = cursor.fetchone()
    
    if not network_row:
        conn.close()
        trace.append("[PASS] No agent identity found. Defaulting to 50.")
        return 50.0, trace
        
    network_score, net_trace = _compute_score_for_row(network_row)
    trace.append("[INFO] --- Network Trust ---")
    trace.extend(net_trace)
    
    # 2. Get Local Identity
    cursor.execute("SELECT * FROM agent_identities WHERE agent_id = ? AND merchant_id = ?", (agent_id, merchant_id))
    local_row = cursor.fetchone()
    conn.close()
    
    if local_row:
        local_score, loc_trace = _compute_score_for_row(local_row)
        trace.append("[INFO] --- Local Trust ---")
        trace.extend(loc_trace)
    else:
        local_score = 50.0
        trace.append("[INFO] --- Local Trust ---")
        trace.append("[PASS] No local history. Defaulting to 50.")
    
    # 3. Blend Scores
    config = get_merchant_config(merchant_id)
    if not config:
        trace.append("[WARN] No merchant config, using 100% local score.")
        return local_score, trace
        
    network_enabled = config.get("network_trust_enabled", True)
    weight = config.get("network_trust_weight", 0.5)
    
    if not network_enabled:
        trace.append("[INFO] Network trust disabled in config. Using 100% local score.")
        return local_score, trace
        
    final_score = (network_score * weight) + (local_score * (1 - weight))
    trace.append(f"[INFO] Blended Score: (Network {network_score:.1f} * {weight}) + (Local {local_score:.1f} * {1-weight}) = {final_score:.1f}")
    
    return _clamp(final_score), trace

def _compute_score_for_row(row) -> Tuple[float, List[str]]:
    trace = []
    
    # Determine if it's a network passport or local identity based on column names
    is_network = "clean_transactions" in row.keys()
    
    if is_network:
        total = row["total_transactions"]
        clean = row["clean_transactions"]
        blocked = row["blocked_attempts"]
        flagged = row["flagged_attempts"]
    else:
        # For local identity, we don't currently track detailed blocks/flags, 
        # so we fallback to a simpler metric or just return the stored score
        # Since Phase 1 asks to rewrite the formula for the "Trust Engine", 
        # the formula applies cleanly to the network passport.
        score = row["local_trust_score"]
        total = row["local_transaction_count"]
        trace.append(f"[INFO] Using stored local score: {score:.1f} ({total} transactions)")
        return score, trace
        
    if total == 0:
        trace.append("[INFO] No transactions. Base 50.")
        return 50.0, trace
        
    success_rate = clean / total
    capped_volume = min(total, 20)
    success_rate_weighted = success_rate * capped_volume * 2
    
    trace.append(f"[+] Success Bonus: +{success_rate_weighted:.1f} ({clean}/{total} clean)")
    
    # Recency decay for penalties
    last_updated = row["last_updated"]
    last_dt = datetime.fromisoformat(last_updated)
    days_since = (datetime.utcnow() - last_dt).days
    
    recency_factor = max(0.5, 1.0 - (days_since * 0.1))
    
    penalty = (blocked * 15 + flagged * 5) * recency_factor
    
    if penalty > 0:
        trace.append(f"[-] Penalty: -{penalty:.1f} ({blocked} blocks, {flagged} flags, recency factor {recency_factor:.2f})")
    
    score = 50 + min(success_rate_weighted, 40) - penalty
    score = _clamp(score)
    trace.append(f"[=] Computed Score: {score:.1f}")
    
    return score, trace

def _clamp(val: float) -> float:
    return max(0.0, min(100.0, val))

def update_trust_ledger(agent_id: str, merchant_id: str, event_outcome: str):
    """
    Updates the agent's trust scores.
    event_outcome should be 'CLEAN', 'BLOCKED', or 'FLAGGED'.
    """
    if event_outcome not in ["CLEAN", "BLOCKED", "FLAGGED"]:
        return
        
    # We no longer apply static deltas. We just increment counters.
    now = datetime.utcnow().isoformat()
    
    conn = get_connection()
    cursor = conn.cursor()
    
    try:
        cursor.execute("BEGIN IMMEDIATE")
        
        # 1. Update Network Passport counters
        cursor.execute("SELECT * FROM agent_passport WHERE agent_id = ?", (agent_id,))
        passport = cursor.fetchone()
        
        if passport:
            clean = passport["clean_transactions"] + (1 if event_outcome == "CLEAN" else 0)
            blocked = passport["blocked_attempts"] + (1 if event_outcome == "BLOCKED" else 0)
            flagged = passport["flagged_attempts"] + (1 if event_outcome == "FLAGGED" else 0)
            total = passport["total_transactions"] + 1
            
            mock_row = {
                "clean_transactions": clean,
                "blocked_attempts": blocked,
                "flagged_attempts": flagged,
                "total_transactions": total,
                "last_updated": now
            }
            new_net_score, _ = _compute_score_for_row(mock_row)
            
            cursor.execute('''
                UPDATE agent_passport 
                SET network_trust_score = ?, total_transactions = ?, clean_transactions = ?, blocked_attempts = ?, flagged_attempts = ?, last_updated = ?
                WHERE agent_id = ?
            ''', (new_net_score, total, clean, blocked, flagged, now, agent_id))
        else:
            clean = 1 if event_outcome == "CLEAN" else 0
            blocked = 1 if event_outcome == "BLOCKED" else 0
            flagged = 1 if event_outcome == "FLAGGED" else 0
            total = 1
            
            mock_row = {
                "clean_transactions": clean,
                "blocked_attempts": blocked,
                "flagged_attempts": flagged,
                "total_transactions": total,
                "last_updated": now
            }
            new_net_score, _ = _compute_score_for_row(mock_row)
            
            cursor.execute('''
                INSERT INTO agent_passport (agent_id, network_trust_score, total_transactions, clean_transactions, blocked_attempts, flagged_attempts, first_seen_at, last_updated)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (agent_id, new_net_score, total, clean, blocked, flagged, now, now))
            
        # 2. Update Local Identity
        # Local still needs a stored score since it lacks granular columns
        cursor.execute("SELECT * FROM agent_identities WHERE agent_id = ? AND merchant_id = ?", (agent_id, merchant_id))
        identity = cursor.fetchone()
        
        delta = 2.0 if event_outcome == "CLEAN" else (-15.0 if event_outcome == "BLOCKED" else -5.0)
        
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
