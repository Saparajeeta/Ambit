import streamlit as st
import sqlite3
import pandas as pd
import json
import os
import requests
import uuid

st.set_page_config(page_title="Ambit Audit Dashboard", layout="wide")

DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'audit_logs.db')

def get_logs():
    if not os.path.exists(DB_PATH):
        return pd.DataFrame()
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM logs ORDER BY timestamp DESC", conn)
    conn.close()
    return df

st.title("Ambit - Agentic Checkout Audit Trail")
st.markdown("Monitor every decision made by the AI agent and the gating layer.")

# Initialize dynamic session
if "session_id" not in st.session_state:
    st.session_state.session_id = str(uuid.uuid4())

st.sidebar.title("Chat with Agent")
st.sidebar.markdown(f"**Session ID:** `{st.session_state.session_id[:8]}`")
user_query = st.sidebar.text_input("What do you want to buy?")
if st.sidebar.button("Send") and user_query:
    with st.spinner("Agent is thinking..."):
        try:
            res = requests.post(
                "http://localhost:8000/chat",
                json={"session_id": st.session_state.session_id, "query": user_query}
            )
            if res.status_code == 200:
                data = res.json()
                st.sidebar.success("Success!")
                st.sidebar.markdown(f"**Agent Reply:** {data.get('agent_reply')}")
            else:
                st.sidebar.error(f"Error: {res.status_code}")
        except Exception as e:
            st.sidebar.error("Could not connect to FastAPI backend. Is it running?")

df = get_logs()

if df.empty:
    st.info("No audit logs found yet. Start interacting with the backend to generate logs.")
else:
    # Stats
    st.header("Quick Stats")
    col1, col2, col3, col4 = st.columns(4)
    
    total_logs = len(df)
    total_gating = len(df[df['event_type'] == 'GATING_CHECK'])
    gating_approved = len(df[(df['event_type'] == 'GATING_CHECK') & (df['status'] == 'APPROVED')])
    gating_blocked = len(df[(df['event_type'] == 'GATING_CHECK') & (df['status'] == 'BLOCKED')])
    
    col1.metric("Total Events Logged", total_logs)
    col2.metric("Total Checkouts Attempted", total_gating)
    col3.metric("Checkouts Approved", gating_approved)
    col4.metric("Checkouts Blocked", gating_blocked)
    
    st.divider()
    
    st.header("Live Audit Feed")
    
    for _, row in df.iterrows():
        with st.container():
            col_icon, col_content = st.columns([1, 11])
            
            event_type = row['event_type']
            status = row['status']
            
            with col_icon:
                if event_type == 'AGENT_ACTION':
                    st.markdown("🤖")
                elif event_type == 'GATING_CHECK':
                    st.markdown("🛡️" if status == "APPROVED" else "🛑")
                else:
                    st.markdown("💳")
                    
            with col_content:
                st.markdown(f"**{event_type}** - {row['timestamp']} (Session: {row['session_id']})")
                
                if status == "BLOCKED" or status == "FAILED":
                    st.error(f"**Status:** {status} | **Reason:** {row['reason']}")
                elif status == "APPROVED" or status == "SUCCESS":
                    st.success(f"**Status:** {status} | **Reason:** {row['reason']}")
                else:
                    st.info(f"**Reason/Notes:** {row['reason']}")
                
                with st.expander("View Raw Details (JSON)"):
                    try:
                        details_dict = json.loads(row['details'])
                        st.json(details_dict)
                    except json.JSONDecodeError:
                        st.write(row['details'])
            st.divider()
