import sqlite3
import json
from datetime import datetime
import os

DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'audit_logs.db')

def get_connection():
    conn = sqlite3.connect(DB_PATH)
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
            status TEXT
        )
    ''')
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
            spend_cap_inr INTEGER NOT NULL,
            max_hardware_items INTEGER NOT NULL
        )
    ''')
    
    # Initialize default values if not present
    cursor.execute('INSERT OR IGNORE INTO merchant_config (merchant_id, spend_cap_inr, max_hardware_items) VALUES (?, ?, ?)', ('merchant_a', 50000, 2))
    cursor.execute('INSERT OR IGNORE INTO merchant_config (merchant_id, spend_cap_inr, max_hardware_items) VALUES (?, ?, ?)', ('merchant_b', 5000, 1))
    
    conn.commit()
    conn.close()

def log_event(session_id: str, merchant_id: str, actor_type: str, event_type: str, details: dict, reason: str = "", status: str = "INFO"):
    """
    Logs an event to the SQLite database.
    event_type: 'AGENT_ACTION', 'GATING_CHECK', 'PAYMENT_ATTEMPT'
    """
    conn = get_connection()
    cursor = conn.cursor()
    timestamp = datetime.utcnow().isoformat()
    cursor.execute('''
        INSERT INTO logs (timestamp, session_id, merchant_id, actor_type, event_type, details, reason, status)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (timestamp, session_id, merchant_id, actor_type, event_type, json.dumps(details), reason, status))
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
    cursor.execute('SELECT spend_cap_inr, max_hardware_items FROM merchant_config WHERE merchant_id = ?', (merchant_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        return {"spend_cap_inr": row["spend_cap_inr"], "max_hardware_items": row["max_hardware_items"]}
    return {}

def update_merchant_config(merchant_id: str, spend_cap_inr: int, max_hardware_items: int):
    """
    Updates the dynamic gating configuration. EXCLUSIVELY CALLED BY ADMIN PATH.
    """
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO merchant_config (merchant_id, spend_cap_inr, max_hardware_items)
        VALUES (?, ?, ?)
        ON CONFLICT(merchant_id) DO UPDATE SET
            spend_cap_inr=excluded.spend_cap_inr,
            max_hardware_items=excluded.max_hardware_items
    ''', (merchant_id, spend_cap_inr, max_hardware_items))
    conn.commit()
    conn.close()

# Initialize DB when module is imported
init_db()
