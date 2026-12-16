# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

import sqlite3
import json
import os
from datetime import datetime
from audit.logger import get_connection

def get_commerce_overview(merchant_id: str) -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    
    # 1. Total Agent Sessions (Unique session_ids with AI buyer)
    cursor.execute("SELECT COUNT(DISTINCT session_id) FROM logs WHERE merchant_id = ? AND actor_type = 'ai_buyer'", (merchant_id,))
    total_sessions = cursor.fetchone()[0] or 0
    
    # 2. Checkout Attempts (GATING_CHECK events)
    cursor.execute("SELECT status, COUNT(*) as count FROM logs WHERE merchant_id = ? AND event_type = 'GATING_CHECK' GROUP BY status", (merchant_id,))
    gating_rows = cursor.fetchall()
    
    approved = 0
    pending = 0
    blocked = 0
    for r in gating_rows:
        if r['status'] == 'APPROVED': approved = r['count']
        elif r['status'] == 'PENDING_APPROVAL': pending = r['count']
        elif r['status'] == 'BLOCKED': blocked = r['count']
        
    checkout_attempts = approved + pending + blocked
    
    # 3. Agent-attributed GMV (sum of line_total from APPROVED or SUCCESS carts from ai_buyer)
    cursor.execute("SELECT details FROM logs WHERE merchant_id = ? AND event_type = 'GATING_CHECK' AND (status = 'APPROVED' OR status = 'SUCCESS') AND actor_type = 'ai_buyer'", (merchant_id,))
    gmv_rows = cursor.fetchall()
    total_gmv = 0
    for r in gmv_rows:
        try:
            d = json.loads(r['details'])
            cart = d.get('cart', [])
            total_gmv += sum(item.get('line_total', 0) for item in cart)
        except:
            pass
            
    conn.close()
    
    return {
        "total_sessions": total_sessions,
        "checkout_attempts": checkout_attempts,
        "approved": approved,
        "pending": pending,
        "blocked": blocked,
        "agent_attributed_gmv": total_gmv
    }

def get_agent_funnel(merchant_id: str) -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    
    # 1. Sessions
    cursor.execute("SELECT COUNT(DISTINCT session_id) FROM logs WHERE merchant_id = ? AND actor_type = 'ai_buyer'", (merchant_id,))
    sessions = cursor.fetchone()[0] or 0
    
    # 2. Product Discovery (Agent received a query)
    cursor.execute("SELECT COUNT(DISTINCT session_id) FROM chat_history WHERE role = 'user' AND session_id IN (SELECT session_id FROM logs WHERE merchant_id = ?)", (merchant_id,))
    discovery = cursor.fetchone()[0] or 0
    if discovery == 0 and sessions > 0: discovery = sessions # fallback if history missing
    
    # 3. Recommendations & Carts (Agent proposed a cart)
    cursor.execute("SELECT COUNT(DISTINCT session_id) FROM logs WHERE merchant_id = ? AND event_type = 'AGENT_ACTION' AND status = 'SUCCESS'", (merchant_id,))
    recommendations = cursor.fetchone()[0] or 0
    
    # 4. Checkout (GATING_CHECK)
    cursor.execute("SELECT COUNT(DISTINCT session_id) FROM logs WHERE merchant_id = ? AND event_type = 'GATING_CHECK'", (merchant_id,))
    checkout = cursor.fetchone()[0] or 0
    
    # 5. Payment (PAYMENT_ATTEMPT SUCCESS)
    cursor.execute("SELECT COUNT(DISTINCT session_id) FROM logs WHERE merchant_id = ? AND event_type = 'PAYMENT_ATTEMPT' AND status = 'SUCCESS'", (merchant_id,))
    payment = cursor.fetchone()[0] or 0
    
    conn.close()
    
    return {
        "sessions": sessions,
        "discovery": discovery,
        "recommendations": recommendations,
        "checkout": checkout,
        "payment": payment
    }

def get_recommendation_intelligence(merchant_id: str) -> list:
    """Extracts recommended products from recent AGENT_ACTION logs."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT details FROM logs WHERE merchant_id = ? AND event_type = 'AGENT_ACTION' AND status = 'SUCCESS' ORDER BY id DESC LIMIT 50", (merchant_id,))
    rows = cursor.fetchall()
    conn.close()
    
    intelligence = []
    seen_skus = set()
    
    for r in rows:
        try:
            d = json.loads(r['details'])
            cart = d.get('cart_items', [])
            intent = d.get('intent', {})
            reasoning = d.get('reasoning', "Matches stated requirement.")
            
            for item in cart:
                sku = item.get('sku', item.get('id', 'unknown'))
                if sku not in seen_skus:
                    seen_skus.add(sku)
                    intelligence.append({
                        "product": item.get('name', sku),
                        "sku": sku,
                        "reason": reasoning,
                        "intent_category": intent.get("category", "General"),
                        "price": item.get('unit_price', item.get('price_inr', 0)),
                        "accepted": True, # If it reached agent action, it was added to cart
                        "checkout_reached": True 
                    })
        except:
            pass
            
    return intelligence

def get_trust_metrics(merchant_id: str) -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    
    # Global Passport stats
    cursor.execute("SELECT COUNT(*), AVG(network_trust_score) FROM agent_passport")
    row = cursor.fetchone()
    total_verified = row[0] or 0
    avg_network_trust = row[1] or 0.0
    
    # Local Merchant stats
    cursor.execute("SELECT COUNT(*), AVG(local_trust_score) FROM agent_identities WHERE merchant_id = ?", (merchant_id,))
    row_local = cursor.fetchone()
    local_agents = row_local[0] or 0
    avg_local_trust = row_local[1] or 0.0
    
    conn.close()
    return {
        "total_verified_agents": total_verified,
        "avg_network_trust": round(avg_network_trust, 1),
        "local_active_agents": local_agents,
        "avg_local_trust": round(avg_local_trust, 1)
    }

def get_approval_metrics(merchant_id: str) -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT status, COUNT(*) as count FROM pending_approvals WHERE merchant_id = ? GROUP BY status", (merchant_id,))
    rows = cursor.fetchall()
    conn.close()
    
    metrics = {"PENDING": 0, "APPROVED": 0, "REJECTED": 0}
    for r in rows:
        metrics[r['status']] = r['count']
        
    return metrics
def get_liability_summary(merchant_id: str) -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    # Try querying the column. If it was just added and no records exist, this is fine.
    try:
        cursor.execute("SELECT liability_determination, COUNT(*) as count FROM logs WHERE merchant_id = ? AND liability_determination IS NOT NULL GROUP BY liability_determination", (merchant_id,))
        rows = cursor.fetchall()
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    
    summary = {
        "AGENT_WITHIN_MANDATE": 0,
        "AGENT_TRUST_ESCALATED": 0,
        "MERCHANT_CONFIGURATION": 0,
        "MANUAL_OVERRIDE": 0,
        "USER_STEP_UP_APPROVED": 0
    }
    for r in rows:
        liability = r['liability_determination']
        if liability in summary:
            summary[liability] = r['count']
            
    return summary
