import streamlit as st
import sqlite3
import pandas as pd
import json
import os
import requests
import uuid
import altair as alt
import time

st.set_page_config(page_title="Ambit Agentic Checkout", layout="wide", initial_sidebar_state="expanded")

# --- CUSTOM CSS ---
st.markdown("""
<style>
    /* Global Theme Overrides */
    .stApp {
        background-color: #F8F9FB;
        color: #0B1F3A;
        font-family: 'Inter', system-ui, sans-serif;
    }
    
    h1, h2, h3, h4, h5, h6 {
        color: #0B1F3A !important;
        font-weight: 600 !important;
    }
    
    /* Fix Sidebar text visibility in dark mode */
    [data-testid="stSidebar"] h1, 
    [data-testid="stSidebar"] h2, 
    [data-testid="stSidebar"] h3 {
        color: #FFFFFF !important;
    }

    /* Cards */
    .audit-card {
        background: white;
        border-radius: 12px;
        padding: 16px;
        margin-bottom: 12px;
        box-shadow: 0 2px 8px rgba(11, 31, 58, 0.05);
        border: 1px solid #E2E8F0;
        border-left: 4px solid #94A3B8; /* Default gray border */
    }
    
    .audit-card.approved { border-left-color: #16A34A; }
    .audit-card.blocked { border-left-color: #DC2626; }
    .audit-card.pending { border-left-color: #F59E0B; }
    
    /* Buttons / Payment Links */
    .payment-btn {
        display: inline-block;
        background-color: #2B6FF0;
        color: white !important;
        padding: 8px 16px;
        border-radius: 6px;
        text-decoration: none;
        font-weight: 500;
        margin-top: 8px;
    }
    .payment-btn:hover { background-color: #1a56cc; }
    
    /* Chat Bubbles */
    .chat-bubble-user {
        background-color: #2B6FF0;
        color: white;
        padding: 12px;
        border-radius: 12px 12px 0 12px;
        margin: 8px 0 8px 20%;
        text-align: right;
        box-shadow: 0 1px 4px rgba(0,0,0,0.1);
    }
    .chat-bubble-agent {
        background-color: white;
        color: #0B1F3A;
        padding: 12px;
        border-radius: 12px 12px 12px 0;
        margin: 8px 20% 8px 0;
        border: 1px solid #E2E8F0;
        box-shadow: 0 1px 4px rgba(0,0,0,0.05);
    }
</style>
""", unsafe_allow_html=True)

DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'audit_logs_v2.db')

def get_logs(merchant_id: str):
    if not os.path.exists(DB_PATH):
        return pd.DataFrame()
    conn = sqlite3.connect(DB_PATH)
    df = pd.read_sql_query("SELECT * FROM logs WHERE merchant_id = ? ORDER BY timestamp DESC", conn, params=(merchant_id,))
    conn.close()
    return df

with st.sidebar:
    st.image("https://razorpay.com/assets/razorpay-logo-white.svg", width=150)
    st.title("Navigation")
    
    view_mode = st.radio("View", ["Transactions & Guardrails", "Agent Passport (Trust Ledger)"])
    
    st.divider()
    
    st.title("Settings")
    
    selected_merchant = st.selectbox("Active Merchant", ["merchant_a", "merchant_b"], help="Switch merchants to see dynamic routing and constraints.")
    
    st.divider()
    
    with st.expander("Admin & Developer Tools", expanded=False):
        st.markdown("### Danger Zone")
        with st.form("reset_form"):
            st.markdown("Clear all database logs and trust scores to start a fresh demo.")
            admin_token = st.text_input("Admin Token", type="password")
            confirm_str = st.text_input("Type 'RESET' to confirm")
            submitted = st.form_submit_button("Reset All Demo Data", type="primary")
            
            if submitted:
                import requests
                api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
                try:
                    resp = requests.post(f"{api_base}/admin/reset", headers={"X-Admin-Token": admin_token}, json={"confirmation": confirm_str})
                    if resp.status_code == 200:
                        st.session_state.chat_history = []
                        st.success("Database wiped successfully!")
                        time.sleep(1)
                        st.rerun()
                    else:
                        st.error(f"Reset failed: {resp.json().get('detail', 'Unknown error')}")
                except Exception as e:
                    st.error(f"API Connection Error: {e}")
        
    st.divider()
    st.title("Filters")
    actor_filter = st.radio("View Actor Type", ["All", "Human", "AI Buyer"], help="Toggle between human interactions and the autonomous AI buyer demo.")
    
    # Reset session if merchant changes
    if "current_merchant" not in st.session_state or st.session_state.current_merchant != selected_merchant:
        st.session_state.session_id = str(uuid.uuid4())
        st.session_state.current_merchant = selected_merchant
        st.session_state.chat_history = []
        
    st.divider()
    
    st.title("Agentic Directory Lookup")
    st.markdown("Check an agent's standing before engaging with it.")
    lookup_agent_id = st.text_input("Enter Agent ID to lookup:")
    if st.button("Check Directory", type="secondary"):
        if lookup_agent_id:
            try:
                api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
                dir_res = requests.get(f"{api_base}/directory/agent/{lookup_agent_id}")
                if dir_res.status_code == 200:
                    data = dir_res.json()
                    st.json(data)
                else:
                    st.error("Could not fetch directory info.")
            except Exception as e:
                st.error("API Connection Error.")
    
    st.divider()
    
    st.title("Sales Agent Chat")
    
    # Render chat history bubbles
    for msg in st.session_state.chat_history:
        if msg["role"] == "user":
            st.markdown(f'<div class="chat-bubble-user">{msg["content"]}</div>', unsafe_allow_html=True)
        else:
            st.markdown(f'<div class="chat-bubble-agent">{msg["content"]}</div>', unsafe_allow_html=True)
            
    user_query = st.chat_input("Ask for a product...")
    if user_query:
        st.session_state.chat_history.append({"role": "user", "content": user_query})
        st.rerun()

# Execute chat API call after rerun if user just submitted
if len(st.session_state.chat_history) > 0 and st.session_state.chat_history[-1]["role"] == "user":
    user_query = st.session_state.chat_history[-1]["content"]
    with st.sidebar:
        with st.spinner("Thinking..."):
            try:
                api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
                merchant_key = os.environ.get("MERCHANT_A_KEY", "") if selected_merchant == "merchant_a" else os.environ.get("MERCHANT_B_KEY", "")
                res = requests.post(
                    f"{api_base}/chat",
                    headers={"X-Merchant-Key": merchant_key},
                    json={
                        "session_id": st.session_state.session_id, 
                        "query": user_query,
                        "merchant_id": selected_merchant
                    }
                )
                if res.status_code == 200:
                    data = res.json()
                    st.session_state.chat_history.append({"role": "agent", "content": data.get("agent_reply")})
                    st.rerun()
                else:
                    st.error(f"Error: {res.status_code}")
            except Exception as e:
                st.error("Could not connect to FastAPI backend.")

# --- MAIN DASHBOARD ---
st.info("**What is this?** Ambit is a bounded agentic checkout system. The AI agent acts as a B2B sales assistant but cannot execute orders. Every cart is intercepted and evaluated by a strict Python gating layer enforcing immutable business rules (e.g., spend caps). This dashboard audits those decisions.")

if view_mode == "Agent Passport (Trust Ledger)":
    st.title("Agent Passport (UAP Simulation)")
    st.markdown("This view demonstrates a central registry for AI agents, allowing portable trust across multiple merchants.")
    
    conn = sqlite3.connect(DB_PATH)
    passports = pd.read_sql_query("SELECT * FROM agent_passport", conn)
    identities = pd.read_sql_query("SELECT * FROM agent_identities", conn)
    configs = pd.read_sql_query("SELECT merchant_id, network_trust_weight, network_trust_enabled FROM merchant_config", conn)
    conn.close()
    
    if passports.empty:
        st.write("No agents registered in the passport ledger yet.")
    else:
        st.subheader("Global Network Reputation")
        st.dataframe(passports, hide_index=True)
        
        st.divider()
        st.subheader("Merchant-Local Identities")
        
        # Join with configs to show the weights
        if not identities.empty:
            merged = pd.merge(identities, configs, on="merchant_id", how="left")
            st.dataframe(merged, hide_index=True)
            
            st.markdown("### How Effective Trust works:")
            st.code("Effective Score = (Network Score * Network Weight) + (Local Score * (1 - Network Weight))")
        else:
            st.write("No local identities yet.")
            
else:
    # --- PENDING APPROVALS PANEL ---
    st.title("Pending Approvals")
    st.markdown("Carts that exceeded auto-approve limits but are within escalation caps. Needs Manager Sign-off (UPI Circle Delegation).")
    
    api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
    
    with st.sidebar:
        admin_token_approvals = st.text_input("Admin Token (For Approvals)", type="password", key="approvals_admin_token")
    
    admin_headers = {"x-admin-token": admin_token_approvals}
    
    try:
        pend_res = requests.get(f"{api_base}/admin/pending-approvals", headers=admin_headers, params={"merchant_id": selected_merchant})
        if pend_res.status_code == 200:
            approvals = pend_res.json().get("approvals", [])
            if not approvals:
                st.write("No pending approvals at this time.")
            else:
                for apprv in approvals:
                    with st.container():
                        st.markdown(f"**Approval ID:** `{apprv['approval_id']}` | **Amount:** ₹{apprv['amount']} | **Session:** `{apprv['session_id']}`")
                        col_a, col_b, col_c = st.columns([1, 1, 8])
                        with col_a:
                            if st.button("Approve", key=f"app_{apprv['approval_id']}"):
                                requests.post(f"{api_base}/admin/approve/{apprv['approval_id']}", headers=admin_headers)
                                st.rerun()
                        with col_b:
                            if st.button("Reject", key=f"rej_{apprv['approval_id']}"):
                                requests.post(f"{api_base}/admin/reject/{apprv['approval_id']}", headers=admin_headers)
                                st.rerun()
                        st.divider()
    except Exception as e:
        st.error("Could not fetch pending approvals.")
    
    st.title("Transactions & Guardrails")
    st.markdown(f"**Merchant ID:** `{selected_merchant}`")
    
    df = get_logs(selected_merchant)
    
    if actor_filter == "Human":
        df = df[df['actor_type'] == 'human']
    elif actor_filter == "AI Buyer":
        df = df[df['actor_type'] == 'ai_buyer']
    
    if df.empty:
        st.info(f"No audit logs found for {selected_merchant}. Start chatting to generate data!")
    else:
        # --- ANALYTICS ---
        df['timestamp'] = pd.to_datetime(df['timestamp'])
        
        col1, col2, col3 = st.columns([1, 1, 1])
        
        with col1:
            st.subheader("Transaction Volume", help="Timeline of all events in the system.")
            vol_chart = alt.Chart(df).mark_line(point=True, color="#2B6FF0").encode(
                x=alt.X('timestamp:T', title='Time'),
                y=alt.Y('count():Q', title='Events')
            ).properties(height=250)
            st.altair_chart(vol_chart, width="stretch")
            
        with col2:
            st.subheader("Gating Status", help="Green = Approved by code. Red = Blocked by code limits.")
            gating_df = df[df['event_type'] == 'GATING_CHECK']
            if not gating_df.empty:
                donut = alt.Chart(gating_df).mark_arc(innerRadius=50).encode(
                    theta=alt.Theta(field="status", aggregate="count"),
                    color=alt.Color(field="status", scale=alt.Scale(domain=['APPROVED', 'PENDING_APPROVAL', 'BLOCKED'], range=['#16A34A', '#F59E0B', '#DC2626'])),
                    tooltip=['status', 'count()']
                ).properties(height=250)
                st.altair_chart(donut, width="stretch")
            else:
                st.write("No gating checks yet.")
                
        with col3:
            st.subheader("Block Reasons", help="Why did the code override the LLM's decision?")
            blocked_df = df[(df['event_type'] == 'GATING_CHECK') & (df['status'] == 'BLOCKED')]
            if not blocked_df.empty:
                bar = alt.Chart(blocked_df).mark_bar(color="#DC2626").encode(
                    x=alt.X('count():Q', title='Count'),
                    y=alt.Y('reason:N', title='', sort='-x', axis=alt.Axis(labelLimit=150)),
                    tooltip=['reason', 'count()']
                ).properties(height=250)
                st.altair_chart(bar, width="stretch")
            else:
                st.write("No blocks yet.")
    
        st.divider()
        
        # --- AUDIT FEED ---
        st.subheader("Audit Feed")
        
        webhook_events = df[df['event_type'] == 'WEBHOOK_EVENT']
        
        for _, row in df.iterrows():
            status = row['status']
            event_type = row['event_type']
            
            css_class = "audit-card"
            if status in ["APPROVED", "SUCCESS"]: css_class += " approved"
            elif status in ["BLOCKED", "FAILED"]: css_class += " blocked"
            elif status == "PENDING_APPROVAL": css_class += " pending"
            
            # Build card HTML
            details_html = ""
            if event_type == "PAYMENT_ATTEMPT" and status == "SUCCESS":
                details = json.loads(row['details'])
                receipt_id = details.get('receipt_id', '')
                payment_link = details.get('payment_link', {}).get('short_url', '')
                
                payment_status = "Pending ⏳"
                if receipt_id:
                    webhook_rows = webhook_events[webhook_events['details'].str.contains(receipt_id, na=False)]
                    if not webhook_rows.empty:
                        latest_status = webhook_rows.iloc[0]['status']
                        if latest_status == "SUCCESS":
                            payment_status = "Paid ✅"
                        elif latest_status == "FAILED":
                            payment_status = "Failed ❌"
                
                if payment_status == "Pending ⏳" and payment_link:
                    details_html = f"<br><span style='font-weight: 500;'>Payment:</span> {payment_status} <a href='{payment_link}' target='_blank' class='payment-btn' style='margin-left: 10px;'>Pay Now</a>"
                else:
                    details_html = f"<br><span style='font-weight: 500;'>Payment:</span> {payment_status}"
                    
            # Determine Icon
            icon = "💳"
            if event_type == 'AGENT_ACTION': icon = "🤖"
            elif event_type == 'GATING_CHECK': icon = "🛡️"
            
            st.markdown(f"""
            <div class="{css_class}">
                <strong style="color: #0B1F3A;">{icon} {event_type}</strong> 
                <span style="color: #64748B; font-size: 0.9em;">| {row['timestamp'].strftime('%Y-%m-%d %H:%M:%S')}</span>
                <span style="float:right; font-size:1.2em;" title="Actor Type">{"👤" if row['actor_type'] == 'human' else "🤖 (AI Buyer)"}</span>
                <br>
                <span style="font-weight: 500;">Status:</span> {status}<br>
                <span style="font-weight: 500;">Reason:</span> {row['reason']}
                {details_html}
            </div>
            """, unsafe_allow_html=True)
