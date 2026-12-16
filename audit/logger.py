# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

import sqlite3
import json
from datetime import datetime
import os
import hashlib

# AMBIT_DB_PATH lets tests / demos run against an isolated database file.
DB_PATH = os.environ.get("AMBIT_DB_PATH") or os.path.join(os.path.dirname(__file__), '..', 'audit_logs_v2.db')

def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            session_id TEXT NOT NULL,
            merchant_id TEXT NOT NULL,
            actor_type TEXT NOT NULL DEFAULT 'human',
            event_type TEXT NOT NULL,
            details TEXT,
            reason TEXT,
            status TEXT,
            pii_hash TEXT,
            customer_pii TEXT,
            prev_hash TEXT,
            entry_hash TEXT
        )
    ''')
    try:
        cursor.execute("ALTER TABLE logs ADD COLUMN liability_determination TEXT")
    except sqlite3.OperationalError:
        pass
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS chat_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS merchant_config (
            merchant_id TEXT PRIMARY KEY,
            spend_cap_floor_inr INTEGER NOT NULL,
            spend_cap_ceiling_inr INTEGER NOT NULL,
            escalation_floor_inr INTEGER NOT NULL,
            escalation_ceiling_inr INTEGER NOT NULL,
            max_hardware_items INTEGER NOT NULL,
            network_trust_weight REAL NOT NULL DEFAULT 0.5,
            network_trust_enabled BOOLEAN NOT NULL DEFAULT 1,
            capability_restriction_enabled BOOLEAN NOT NULL DEFAULT 0,
            api_key_hash TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS pending_approvals (
            approval_id TEXT PRIMARY KEY,
            session_id TEXT NOT NULL,
            merchant_id TEXT NOT NULL,
            agent_id TEXT NOT NULL,
            cart_details TEXT NOT NULL,
            amount INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'PENDING'
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS agent_passport (
            agent_id TEXT PRIMARY KEY,
            network_trust_score REAL NOT NULL DEFAULT 50.0,
            total_transactions INTEGER NOT NULL DEFAULT 0,
            clean_transactions INTEGER NOT NULL DEFAULT 0,
            blocked_attempts INTEGER NOT NULL DEFAULT 0,
            flagged_attempts INTEGER NOT NULL DEFAULT 0,
            capabilities TEXT,
            first_seen_at TEXT NOT NULL,
            last_updated TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS agent_identities (
            agent_id TEXT NOT NULL,
            merchant_id TEXT NOT NULL,
            local_trust_score REAL NOT NULL DEFAULT 50.0,
            local_transaction_count INTEGER NOT NULL DEFAULT 0,
            first_seen_at TEXT NOT NULL,
            last_updated TEXT NOT NULL,
            PRIMARY KEY (agent_id, merchant_id)
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS agent_mandates (
            mandate_id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            merchant_id TEXT NOT NULL,
            allowed_categories TEXT NOT NULL,
            max_spend_inr INTEGER NOT NULL,
            issued_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            signature TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS transaction_tokens (
            token_id TEXT PRIMARY KEY,
            merchant_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            cart_hash TEXT NOT NULL,
            amount_inr INTEGER NOT NULL,
            expires_at TEXT NOT NULL,
            used BOOLEAN NOT NULL DEFAULT 0
        )
    ''')
    

    # ------------------------------------------------------------------
    # v2 schema: cryptographic agent identity, mandate budgets, payment
    # lifecycle (orders + webhooks).  All additive / backwards compatible.
    # ------------------------------------------------------------------
    for ddl in (
        "ALTER TABLE agent_mandates ADD COLUMN budget_inr INTEGER",
        "ALTER TABLE agent_mandates ADD COLUMN reserved_inr INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agent_mandates ADD COLUMN spent_inr INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE agent_mandates ADD COLUMN revoked_at TEXT",
        "ALTER TABLE agent_mandates ADD COLUMN revoked_reason TEXT",
        "ALTER TABLE agent_mandates ADD COLUMN sig_version INTEGER NOT NULL DEFAULT 1",
        "ALTER TABLE agent_passport ADD COLUMN disputed_attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE pending_approvals ADD COLUMN mandate_id TEXT",
        "ALTER TABLE pending_approvals ADD COLUMN agent_proof TEXT",
    ):
        try:
            cursor.execute(ddl)
        except sqlite3.OperationalError:
            pass  # column already exists

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS agent_keys (
            key_id TEXT PRIMARY KEY,
            agent_id TEXT NOT NULL,
            public_key_b64 TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ACTIVE',
            label TEXT,
            created_at TEXT NOT NULL,
            status_changed_at TEXT,
            status_reason TEXT
        )
    ''')
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_agent_keys_agent ON agent_keys(agent_id)")
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS agent_nonces (
            key_id TEXT NOT NULL,
            nonce TEXT NOT NULL,
            seen_at REAL NOT NULL,
            PRIMARY KEY (key_id, nonce)
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY,
            merchant_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            agent_id TEXT NOT NULL DEFAULT '',
            actor_type TEXT NOT NULL DEFAULT 'human',
            mandate_id TEXT,
            approval_id TEXT,
            receipt TEXT,
            amount_inr INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'CREATED',
            payment_id TEXT,
            payment_method TEXT,
            failed_attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            refunded_inr INTEGER NOT NULL DEFAULT 0,
            refund_status TEXT NOT NULL DEFAULT 'NONE',
            dispute_id TEXT,
            dispute_status TEXT NOT NULL DEFAULT 'NONE',
            dispute_amount_inr INTEGER NOT NULL DEFAULT 0,
            dispute_reason_code TEXT,
            dispute_respond_by INTEGER,
            dispute_trust_level INTEGER NOT NULL DEFAULT 0,
            budget_state TEXT NOT NULL DEFAULT 'NONE',
            liability_determination TEXT,
            simulated INTEGER NOT NULL DEFAULT 0,
            cart_json TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            paid_at TEXT
        )
    ''')
    # Hot paths in audit/analytics.py and the receipt lookup filter logs by these columns.
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_logs_merchant_event ON logs(merchant_id, event_type, status)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_logs_session_event ON logs(session_id, event_type)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_chat_history_session ON chat_history(session_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_session ON orders(session_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_agent ON orders(agent_id, created_at)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_payment ON orders(payment_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_receipt ON orders(receipt)")
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS webhook_events (
            event_id TEXT PRIMARY KEY,
            event_type TEXT NOT NULL,
            order_id TEXT,
            received_at TEXT NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'RECEIVED',
            detail TEXT
        )
    ''')

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_webhook_events_order ON webhook_events(order_id)")

    # ------------------------------------------------------------------
    # v3 schema: buyer (principal) controls, notifications / outbound
    # webhooks, verifiable-intent receipts. Additive / backwards compatible.
    # ------------------------------------------------------------------
    for ddl in (
        "ALTER TABLE agent_mandates ADD COLUMN principal_id TEXT",
        "ALTER TABLE agent_mandates ADD COLUMN policy_json TEXT",
        "ALTER TABLE pending_approvals ADD COLUMN approver_type TEXT NOT NULL DEFAULT 'MERCHANT'",
        "ALTER TABLE pending_approvals ADD COLUMN principal_id TEXT",
        "ALTER TABLE pending_approvals ADD COLUMN otp_hash TEXT",
        "ALTER TABLE pending_approvals ADD COLUMN otp_expires_at TEXT",
        "ALTER TABLE pending_approvals ADD COLUMN otp_attempts INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE pending_approvals ADD COLUMN decided_at TEXT",
        "ALTER TABLE pending_approvals ADD COLUMN decided_by TEXT",
        "ALTER TABLE orders ADD COLUMN receipt_jws TEXT",
    ):
        try:
            cursor.execute(ddl)
        except sqlite3.OperationalError:
            pass

    cursor.execute('''
        CREATE TABLE IF NOT EXISTS principals (
            principal_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            contact TEXT,
            token_hash TEXT NOT NULL,
            frozen INTEGER NOT NULL DEFAULT 0,
            frozen_reason TEXT,
            created_at TEXT NOT NULL
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS notifications (
            id TEXT PRIMARY KEY,
            recipient_type TEXT NOT NULL,
            recipient_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            title TEXT NOT NULL,
            payload TEXT NOT NULL,
            secret TEXT,
            created_at TEXT NOT NULL,
            read_at TEXT,
            delivery_status TEXT NOT NULL DEFAULT 'N/A',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt_at TEXT,
            last_error TEXT
        )
    ''')
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_notif_recipient ON notifications(recipient_type, recipient_id, created_at)")
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS merchant_webhooks (
            merchant_id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            secret TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        )
    ''')

    # Initialize default values if not present
    try:
        from config.tuned_params import (
            DEFAULT_MERCHANT_A_SPEND_FLOOR, DEFAULT_MERCHANT_A_SPEND_CEILING,
            DEFAULT_MERCHANT_A_ESCALATION_FLOOR, DEFAULT_MERCHANT_A_ESCALATION_CEILING, 
            DEFAULT_MERCHANT_A_MAX_HW, DEFAULT_MERCHANT_A_NETWORK_TRUST_WEIGHT, DEFAULT_MERCHANT_A_NETWORK_TRUST_ENABLED, MERCHANT_A_KEY,
            DEFAULT_MERCHANT_B_SPEND_FLOOR, DEFAULT_MERCHANT_B_SPEND_CEILING,
            DEFAULT_MERCHANT_B_ESCALATION_FLOOR, DEFAULT_MERCHANT_B_ESCALATION_CEILING, 
            DEFAULT_MERCHANT_B_MAX_HW, DEFAULT_MERCHANT_B_NETWORK_TRUST_WEIGHT, DEFAULT_MERCHANT_B_NETWORK_TRUST_ENABLED, MERCHANT_B_KEY
        )
    except ImportError:
        from config.tuned_params_example import (
            DEFAULT_MERCHANT_A_SPEND_FLOOR, DEFAULT_MERCHANT_A_SPEND_CEILING,
            DEFAULT_MERCHANT_A_ESCALATION_FLOOR, DEFAULT_MERCHANT_A_ESCALATION_CEILING, 
            DEFAULT_MERCHANT_A_MAX_HW, DEFAULT_MERCHANT_A_NETWORK_TRUST_WEIGHT, DEFAULT_MERCHANT_A_NETWORK_TRUST_ENABLED, MERCHANT_A_KEY,
            DEFAULT_MERCHANT_B_SPEND_FLOOR, DEFAULT_MERCHANT_B_SPEND_CEILING,
            DEFAULT_MERCHANT_B_ESCALATION_FLOOR, DEFAULT_MERCHANT_B_ESCALATION_CEILING, 
            DEFAULT_MERCHANT_B_MAX_HW, DEFAULT_MERCHANT_B_NETWORK_TRUST_WEIGHT, DEFAULT_MERCHANT_B_NETWORK_TRUST_ENABLED, MERCHANT_B_KEY
        )
        
    hash_a = hashlib.sha256(MERCHANT_A_KEY.encode()).hexdigest()
    hash_b = hashlib.sha256(MERCHANT_B_KEY.encode()).hexdigest()
    
    cursor.execute('''
        INSERT OR IGNORE INTO merchant_config 
        (merchant_id, spend_cap_floor_inr, spend_cap_ceiling_inr, escalation_floor_inr, escalation_ceiling_inr, max_hardware_items, network_trust_weight, network_trust_enabled, capability_restriction_enabled, api_key_hash) 
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
    ''', ('merchant_a', DEFAULT_MERCHANT_A_SPEND_FLOOR, DEFAULT_MERCHANT_A_SPEND_CEILING, DEFAULT_MERCHANT_A_ESCALATION_FLOOR, DEFAULT_MERCHANT_A_ESCALATION_CEILING, DEFAULT_MERCHANT_A_MAX_HW, DEFAULT_MERCHANT_A_NETWORK_TRUST_WEIGHT, DEFAULT_MERCHANT_A_NETWORK_TRUST_ENABLED, hash_a))
    
    cursor.execute('''
        INSERT OR IGNORE INTO merchant_config 
        (merchant_id, spend_cap_floor_inr, spend_cap_ceiling_inr, escalation_floor_inr, escalation_ceiling_inr, max_hardware_items, network_trust_weight, network_trust_enabled, capability_restriction_enabled, api_key_hash) 
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
    ''', ('merchant_b', DEFAULT_MERCHANT_B_SPEND_FLOOR, DEFAULT_MERCHANT_B_SPEND_CEILING, DEFAULT_MERCHANT_B_ESCALATION_FLOOR, DEFAULT_MERCHANT_B_ESCALATION_CEILING, DEFAULT_MERCHANT_B_MAX_HW, DEFAULT_MERCHANT_B_NETWORK_TRUST_WEIGHT, DEFAULT_MERCHANT_B_NETWORK_TRUST_ENABLED, hash_b))
    
    conn.commit()
    conn.close()

def sanitize_for_log(text: str) -> str:
    """Masks any leaked secrets in the log strings."""
    if not text: return text
    for key in ["GEMINI_API_KEY", "RAZORPAY_KEY_SECRET", "RAZORPAY_WEBHOOK_SECRET",
                "ADMIN_TOKEN", "MANDATE_SECRET_KEY", "AMBIT_ATTESTATION_KEY_B64"]:
        val = os.environ.get(key)
        if val and len(val) >= 8 and val in text:
            text = text.replace(val, "***REDACTED***")
    return text

def log_event(session_id: str, merchant_id: str, actor_type: str, event_type: str, details: dict, reason: str = "", status: str = "INFO", liability_determination: str = None):
    """
    Logs an event to the SQLite database with tamper-evident hash chaining and PII hash commitment.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("BEGIN EXCLUSIVE") # Lock for sequential hashing
    
    customer_pii = None
    pii_hash = ""
    
    # Hash Commitment logic for PII
    payment_link = details.get("payment_link", {})
    if isinstance(payment_link, dict) and "customer" in payment_link:
        cust = payment_link["customer"]
        if isinstance(cust, dict):
            customer_pii = json.dumps(cust)
            pii_string = f"{cust.get('name', '')}{cust.get('email', '')}{cust.get('contact', '')}"
            pii_hash = hashlib.sha256(pii_string.encode()).hexdigest()
            # Remove raw PII from the main details JSON
            del details["payment_link"]["customer"]

    details_str = sanitize_for_log(json.dumps(details))
    reason = sanitize_for_log(reason)
    
    # Get prev_hash
    cursor.execute("SELECT entry_hash FROM logs ORDER BY id DESC LIMIT 1")
    row = cursor.fetchone()
    prev_hash = row["entry_hash"] if row and row["entry_hash"] else "GENESIS"
    
    timestamp = datetime.utcnow().isoformat()
    
    # Compute entry_hash
    liability_str = liability_determination if liability_determination else ""
    hash_input = f"{prev_hash}{timestamp}{session_id}{merchant_id}{actor_type}{event_type}{details_str}{reason}{status}{pii_hash}{liability_str}"
    entry_hash = hashlib.sha256(hash_input.encode()).hexdigest()

    cursor.execute('''
        INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status, pii_hash, customer_pii, prev_hash, entry_hash, liability_determination)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (timestamp, session_id, merchant_id, actor_type, event_type, details_str, reason, status, pii_hash, customer_pii, prev_hash, entry_hash, liability_determination))
    
    conn.commit()
    conn.close()

def log_chat_message(session_id: str, role: str, content: str):
    """
    Logs a chat message (user or agent) into the history.
    role: 'user' or 'agent'
    """
    conn = get_connection()
    cursor = conn.cursor()
    timestamp = datetime.utcnow().isoformat()
    cursor.execute('''
        INSERT INTO chat_history (session_id, timestamp, role, content)
        VALUES (?, ?, ?, ?)
    ''', (session_id, timestamp, role, content))
    conn.commit()
    conn.close()

def get_chat_history(session_id: str) -> list:
    """
    Retrieves the chat history for a given session.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT role, content FROM chat_history
        WHERE session_id = ?
        ORDER BY timestamp ASC
    ''', (session_id,))
    rows = cursor.fetchall()
    conn.close()
    return [{"role": row["role"], "content": row["content"]} for row in rows]

def get_merchant_config(merchant_id: str) -> dict:
    """
    Retrieves the current dynamic gating configurations for a merchant.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM merchant_config WHERE merchant_id = ?', (merchant_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row)
    return {}

def update_merchant_config(merchant_id: str, spend_cap_floor: int, spend_cap_ceiling: int, escalation_floor: int, escalation_ceiling: int, max_hardware_items: int, network_trust_weight: float, network_trust_enabled: bool):
    """
    Updates the dynamic gating configuration. EXCLUSIVELY CALLED BY ADMIN PATH.
    """
    conn = get_connection()
    cursor = conn.cursor()
    # keep the existing api_key_hash since admin config doesn't update auth here
    cursor.execute('SELECT api_key_hash FROM merchant_config WHERE merchant_id = ?', (merchant_id,))
    row = cursor.fetchone()
    hash_val = row["api_key_hash"] if row else ""
    
    cursor.execute('''
        INSERT INTO merchant_config (merchant_id, spend_cap_floor_inr, spend_cap_ceiling_inr, escalation_floor_inr, escalation_ceiling_inr, max_hardware_items, network_trust_weight, network_trust_enabled, api_key_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(merchant_id) DO UPDATE SET
            spend_cap_floor_inr=excluded.spend_cap_floor_inr,
            spend_cap_ceiling_inr=excluded.spend_cap_ceiling_inr,
            escalation_floor_inr=excluded.escalation_floor_inr,
            escalation_ceiling_inr=excluded.escalation_ceiling_inr,
            max_hardware_items=excluded.max_hardware_items,
            network_trust_weight=excluded.network_trust_weight,
            network_trust_enabled=excluded.network_trust_enabled
    ''', (merchant_id, spend_cap_floor, spend_cap_ceiling, escalation_floor, escalation_ceiling, max_hardware_items, network_trust_weight, network_trust_enabled, hash_val))
    conn.commit()
    conn.close()

def check_idempotency(receipt_id: str) -> dict:
    """Checks if a payment link was already generated for this exact cart + session."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT details, status FROM logs WHERE event_type='PAYMENT_ATTEMPT' AND details LIKE ?", (f'%"{receipt_id}"%',))
    row = cursor.fetchone()
    conn.close()
    if row:
        details = json.loads(row["details"])
        if details.get("receipt_id") == receipt_id:
            return {"payment_link": details.get("payment_link"), "status": row["status"]}
    return {}

def verify_audit_integrity() -> dict:
    """Walks the hash chain to verify immutability."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM logs ORDER BY id ASC")
    rows = cursor.fetchall()
    conn.close()
    
    prev = "GENESIS"
    for r in rows:
        liability = r.keys() and 'liability_determination' in r.keys() and r['liability_determination']
        liability_str = liability if liability else ""
        hash_input = f"{prev}{r['timestamp']}{r['session_id']}{r['merchant_id']}{r['actor_type']}{r['event_type']}{r['details']}{r['reason']}{r['status']}{r['pii_hash']}{liability_str}"
        expected = hashlib.sha256(hash_input.encode()).hexdigest()
        if expected != r['entry_hash']:
            return {"intact": False, "broken_at_id": r['id']}
        prev = expected
    return {"intact": True, "broken_at_id": None}

def purge_customer_pii(session_id: str) -> int:
    """Deletes raw PII for a session without breaking the hash chain (Hash Commitment)."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE logs SET customer_pii = NULL WHERE session_id = ? AND customer_pii IS NOT NULL", (session_id,))
    rows_affected = cursor.rowcount
    conn.commit()
    conn.close()
    return rows_affected

def get_transaction_velocity(session_id: str) -> int:
    """Returns number of transaction attempts in the last 60 seconds."""
    conn = get_connection()
    cursor = conn.cursor()
    # count GATING_CHECKs or AGENT_ACTIONs in last 60s
    cursor.execute("SELECT timestamp FROM logs WHERE session_id = ? AND event_type = 'AGENT_ACTION' ORDER BY timestamp DESC LIMIT 10", (session_id,))
    rows = cursor.fetchall()
    conn.close()
    
    count = 0
    now = datetime.utcnow()
    for row in rows:
        try:
            ts = datetime.fromisoformat(row["timestamp"])
            if (now - ts).total_seconds() < 60:
                count += 1
        except:
            pass
    return count

def get_historical_average_amount(merchant_id: str) -> float:
    """Returns the historical average APPROVED amount for a merchant."""
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT details FROM logs WHERE merchant_id = ? AND event_type = 'GATING_CHECK' AND status = 'APPROVED'", (merchant_id,))
    rows = cursor.fetchall()
    conn.close()
    
    total = 0
    count = 0
    for row in rows:
        details = json.loads(row["details"])
        cart = details.get("cart", [])
        amount = sum(item.get("price_inr", 0) for item in cart)
        total += amount
        count += 1
    
    return total / count if count > 0 else 0.0

def create_pending_approval(approval_id: str, session_id: str, merchant_id: str, agent_id: str, cart_details: dict, amount: int):
    conn = get_connection()
    cursor = conn.cursor()
    timestamp = datetime.utcnow().isoformat()
    cursor.execute('''
        INSERT INTO pending_approvals (approval_id, session_id, merchant_id, agent_id, cart_details, amount, created_at, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (approval_id, session_id, merchant_id, agent_id, json.dumps(cart_details), amount, timestamp, 'PENDING'))
    conn.commit()
    conn.close()

def update_pending_approval(approval_id: str, status: str):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("UPDATE pending_approvals SET status = ? WHERE approval_id = ?", (status, approval_id))
    conn.commit()
    conn.close()

def get_pending_approval(approval_id: str) -> dict:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM pending_approvals WHERE approval_id = ?", (approval_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return dict(row)
    return {}

def get_pending_approvals(merchant_id: str = None) -> list:
    conn = get_connection()
    cursor = conn.cursor()
    if merchant_id:
        cursor.execute("SELECT * FROM pending_approvals WHERE status = 'PENDING' AND merchant_id = ?", (merchant_id,))
    else:
        cursor.execute("SELECT * FROM pending_approvals WHERE status = 'PENDING'")
    rows = cursor.fetchall()
    conn.close()
    return [dict(row) for row in rows]

def get_recent_committed_spend(session_id: str = "", agent_id: str = "", window_minutes: int = 60) -> int:
    """
    Rolling-window spend that is already committed (order created, not expired)
    for this session OR this cryptographically-identified agent.

    This is what closes the cart-splitting bypass: splitting one large purchase
    into several small ones, or rotating session ids, cannot reset the counter.
    """
    if not session_id and not agent_id:
        return 0
    from datetime import timedelta
    cutoff = (datetime.utcnow() - timedelta(minutes=window_minutes)).isoformat()
    clauses, params = [], [cutoff]
    if session_id:
        clauses.append("session_id = ?")
        params.append(session_id)
    if agent_id:
        clauses.append("agent_id = ?")
        params.append(agent_id)
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(
        f"SELECT COALESCE(SUM(amount_inr), 0) FROM orders WHERE created_at >= ? AND status != 'EXPIRED' AND ({' OR '.join(clauses)})",
        params,
    )
    total = cursor.fetchone()[0] or 0
    conn.close()
    return int(total)

def archive_and_reset_db():
    """
    Safely archives the database file by copying it to a timestamped backup, 
    then deletes transactional data from the current active database to reset the demo 
    without dropping the merchant configuration.
    """
    import shutil
    
    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    archive_path = os.path.join(os.path.dirname(__file__), '..', f'audit_logs_archived_{timestamp}.db')
    
    # 1. Copy the current DB to archive
    shutil.copy2(DB_PATH, archive_path)
    
    # 2. Reset the live DB transactional tables
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("BEGIN EXCLUSIVE")
    cursor.execute("DELETE FROM logs")
    cursor.execute("DELETE FROM agent_passport")
    cursor.execute("DELETE FROM agent_identities")
    cursor.execute("DELETE FROM agent_mandates")
    cursor.execute("DELETE FROM transaction_tokens")
    cursor.execute("DELETE FROM pending_approvals")
    cursor.execute("DELETE FROM chat_history")
    cursor.execute("DELETE FROM orders")
    cursor.execute("DELETE FROM webhook_events")
    cursor.execute("DELETE FROM agent_nonces")
    conn.commit()
    conn.close()

def get_agent_capabilities(agent_id: str) -> list:
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT capabilities FROM agent_passport WHERE agent_id = ?", (agent_id,))
    row = cursor.fetchone()
    conn.close()
    if not row or not row["capabilities"]:
        return ["CAN_SEARCH", "CAN_PURCHASE"]
    return json.loads(row["capabilities"])

# Initialize DB when module is imported
init_db()
