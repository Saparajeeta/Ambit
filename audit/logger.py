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
            event_type TEXT NOT NULL,
            details TEXT,
            reason TEXT,
            status TEXT
        )
    ''')
    conn.commit()
    conn.close()

def log_event(session_id: str, event_type: str, details: dict, reason: str = "", status: str = "INFO"):
    """
    Logs an event to the SQLite database.
    event_type: 'AGENT_ACTION', 'GATING_CHECK', 'PAYMENT_ATTEMPT'
    """
    conn = get_connection()
    cursor = conn.cursor()
    timestamp = datetime.utcnow().isoformat()
    cursor.execute('''
        INSERT INTO logs (timestamp, session_id, event_type, details, reason, status)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (timestamp, session_id, event_type, json.dumps(details), reason, status))
    conn.commit()
    conn.close()

# Initialize DB when module is imported
init_db()
