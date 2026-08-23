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
    [data-testid="stSidebar"] h3,
    [data-testid="stSidebar"] .stMarkdown p {
        color: #FFFFFF !important;
    }
    [data-testid="stSidebar"] {
        background-color: #0B1F3A;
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
    st.title("Ambit (Phase 3)")
    
    view_mode = st.radio("Select View:", ["Buyer / User View", "Merchant View", "Agent Passport View"])
    
    st.divider()
    
    st.title("Settings")
    selected_merchant = st.selectbox("Active Merchant", ["merchant_a", "merchant_b"], help="Switch merchants to see dynamic routing and constraints.")
    
    # Reset session if merchant changes
    if "current_merchant" not in st.session_state or st.session_state.current_merchant != selected_merchant:
        st.session_state.session_id = str(uuid.uuid4())
        st.session_state.current_merchant = selected_merchant
        st.session_state.chat_history = []
        
    st.divider()
    
    with st.expander("Admin & Developer Tools", expanded=False):
        st.markdown("### Danger Zone")
        with st.form("reset_form"):
            st.markdown("Clear all database logs and trust scores to start a fresh demo.")
            admin_token = st.text_input("Admin Token", type="password")
            confirm_str = st.text_input("Type 'RESET' to confirm")
            submitted = st.form_submit_button("Reset All Demo Data", type="primary")
            
            if submitted:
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

api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")

# --- VIEW: BUYER / USER ---
if view_mode == "Buyer / User View":
    st.title("Buyer / User View")
    st.markdown("Interact with the Agentic Checkout assistant. Observe how intent is extracted and validated against business policies in real-time.")
    
    col_chat, col_context = st.columns([6, 4])
    
    with col_chat:
        st.subheader("Sales Agent Chat")
        
        for msg in st.session_state.chat_history:
            if msg["role"] == "user":
                st.markdown(f'<div class="chat-bubble-user">{msg["content"]}</div>', unsafe_allow_html=True)
            else:
                st.markdown(f'<div class="chat-bubble-agent">{msg["content"]}</div>', unsafe_allow_html=True)
                
        user_query = st.chat_input("Ask for a product (e.g. 'I need a POS device')...")
        if user_query:
            st.session_state.chat_history.append({"role": "user", "content": user_query})
            st.rerun()

    # Execute chat API call after rerun if user just submitted
    if len(st.session_state.chat_history) > 0 and st.session_state.chat_history[-1]["role"] == "user":
        user_query = st.session_state.chat_history[-1]["content"]
        with col_context:
            with st.spinner("Thinking & Gating..."):
                try:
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
                        st.session_state.last_intent = data.get("intent", {})
                        st.session_state.last_cart = data.get("cart_items", [])
                        st.session_state.last_trace = data.get("decision_trace", [])
                        st.session_state.last_payment_url = data.get("payment_link_url", "")
                        st.session_state.last_gating_passed = data.get("gating_passed", False)
                        st.session_state.last_gating_reason = data.get("gating_reason", "")
                        st.rerun()
                    else:
                        st.error(f"Error: {res.status_code} - {res.text}")
                except Exception as e:
                    st.error(f"Could not connect to FastAPI backend. {e}")

    with col_context:
        st.subheader("Checkout Context")
        
        if "last_intent" in st.session_state and st.session_state.last_intent:
            with st.expander("🧠 Extracted Intent (Agent Core)", expanded=True):
                st.json(st.session_state.last_intent)
                
        if "last_cart" in st.session_state and st.session_state.last_cart:
            with st.expander("🛒 Proposed Cart", expanded=True):
                st.table(pd.DataFrame(st.session_state.last_cart)[['sku', 'name', 'unit_price', 'quantity', 'line_total']])
                
        if "last_trace" in st.session_state and st.session_state.last_trace:
            with st.expander("🛡️ Decision Trace (Phase 1 Checklist)", expanded=True):
                for item in st.session_state.last_trace:
                    if "[FAIL]" in item or "Risk:" in item and "CRITICAL" in item:
                        st.error(item)
                    elif "[WARN]" in item or "Risk:" in item and "HIGH" in item:
                        st.warning(item)
                    else:
                        st.success(item)
                        
        if "last_payment_url" in st.session_state and st.session_state.last_payment_url:
            st.markdown(f"**Gating Result:** {'✅ Approved' if st.session_state.last_gating_passed else '⚠️ Pending / Blocked'}")
            st.markdown(f"*{st.session_state.last_gating_reason}*")
            st.markdown(f"<a href='{api_base}{st.session_state.last_payment_url}' target='_blank' class='payment-btn'>Proceed to Next Step</a>", unsafe_allow_html=True)

# --- VIEW: MERCHANT ---
elif view_mode == "Merchant View":
    st.title("Merchant Control Center")
    st.markdown(f"**Active Merchant ID:** `{selected_merchant}`")
    
    col_score, col_queue = st.columns([1, 2])
    
    with col_score:
        st.subheader("Agent-Readiness Score")
        st.caption("Heuristic evaluation of catalog suitability for Agentic Checkout.")
        try:
            r_res = requests.get(f"{api_base}/merchant/{selected_merchant}/readiness")
            if r_res.status_code == 200:
                r_data = r_res.json()
                score = r_data.get('overall_readiness_score', 0)
                st.metric("Catalog Readiness", f"{score}%")
                st.write("**Breakdown:**")
                st.json(r_data.get('breakdown', {}))
            else:
                st.warning("Readiness score unavailable.")
        except:
            st.warning("API offline.")
            
    with col_queue:
        st.subheader("Pending Approvals")
        st.caption("Carts exceeding auto-approve limits (requires human manager sign-off via UPI Circle).")
        admin_token_approvals = st.text_input("Admin Token (For Approvals)", type="password", key="approvals_admin_token")
        admin_headers = {"x-admin-token": admin_token_approvals}
        try:
            pend_res = requests.get(f"{api_base}/admin/pending-approvals", headers=admin_headers, params={"merchant_id": selected_merchant})
            if pend_res.status_code == 200:
                approvals = pend_res.json().get("approvals", [])
                if not approvals:
                    st.info("No pending approvals at this time.")
                else:
                    for apprv in approvals:
                        with st.container():
                            st.markdown(f"**Approval ID:** `{apprv['approval_id']}` | **Amount:** ₹{apprv['amount']} | **Session:** `{apprv['session_id']}`")
                            col_a, col_b, col_c = st.columns([2, 2, 6])
                            with col_a:
                                if st.button("Approve", key=f"app_{apprv['approval_id']}", use_container_width=True):
                                    requests.post(f"{api_base}/admin/approve/{apprv['approval_id']}", headers=admin_headers)
                                    st.rerun()
                            with col_b:
                                if st.button("Reject", key=f"rej_{apprv['approval_id']}", use_container_width=True):
                                    requests.post(f"{api_base}/admin/reject/{apprv['approval_id']}", headers=admin_headers)
                                    st.rerun()
                            st.divider()
        except Exception as e:
            st.error("Could not fetch pending approvals. Need valid Admin token.")

    st.divider()
    
    st.subheader("Guardrails & Transactions Audit Trail")
    df = get_logs(selected_merchant)
    
    actor_filter = st.radio("View Actor Type", ["All", "Human", "AI Buyer"], help="Toggle between human interactions and the autonomous AI buyer demo.", horizontal=True)
    if actor_filter == "Human": df = df[df['actor_type'] == 'human']
    elif actor_filter == "AI Buyer": df = df[df['actor_type'] == 'ai_buyer']
    
    if df.empty:
        st.info(f"No audit logs found for {selected_merchant}. Start chatting in Buyer View to generate data!")
    else:
        df['timestamp'] = pd.to_datetime(df['timestamp'])
        
        col1, col2, col3 = st.columns([1, 1, 1])
        with col1:
            st.caption("Transaction Volume")
            vol_chart = alt.Chart(df).mark_line(point=True, color="#2B6FF0").encode(
                x=alt.X('timestamp:T', title='Time'),
                y=alt.Y('count():Q', title='Events')
            ).properties(height=250)
            st.altair_chart(vol_chart, width="stretch")
            
        with col2:
            st.caption("Gating Status")
            gating_df = df[df['event_type'] == 'GATING_CHECK']
            if not gating_df.empty:
                donut = alt.Chart(gating_df).mark_arc(innerRadius=50).encode(
                    theta=alt.Theta(field="status", aggregate="count"),
                    color=alt.Color(field="status", scale=alt.Scale(domain=['APPROVED', 'PENDING_APPROVAL', 'BLOCKED'], range=['#16A34A', '#F59E0B', '#DC2626'])),
                    tooltip=['status', 'count()']
                ).properties(height=250)
                st.altair_chart(donut, width="stretch")
                
        with col3:
            st.caption("Block Reasons")
            blocked_df = df[(df['event_type'] == 'GATING_CHECK') & (df['status'] == 'BLOCKED')]
            if not blocked_df.empty:
                bar = alt.Chart(blocked_df).mark_bar(color="#DC2626").encode(
                    x=alt.X('count():Q', title='Count'),
                    y=alt.Y('reason:N', title='', sort='-x', axis=alt.Axis(labelLimit=150)),
                    tooltip=['reason', 'count()']
                ).properties(height=250)
                st.altair_chart(bar, width="stretch")
            
        # Audit Feed
        st.subheader("Raw Audit Feed")
        webhook_events = df[df['event_type'] == 'WEBHOOK_EVENT']
        
        for _, row in df.iterrows():
            status = row['status']
            event_type = row['event_type']
            
            css_class = "audit-card"
            if status in ["APPROVED", "SUCCESS"]: css_class += " approved"
            elif status in ["BLOCKED", "FAILED"]: css_class += " blocked"
            elif status == "PENDING_APPROVAL": css_class += " pending"
            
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
                        if latest_status == "SUCCESS": payment_status = "Paid ✅"
                        elif latest_status == "FAILED": payment_status = "Failed ❌"
                
                if payment_status == "Pending ⏳" and payment_link:
                    details_html = f"<br><span style='font-weight: 500;'>Payment:</span> {payment_status} <a href='{payment_link}' target='_blank' class='payment-btn' style='margin-left: 10px;'>Pay Now</a>"
                else:
                    details_html = f"<br><span style='font-weight: 500;'>Payment:</span> {payment_status}"
            elif event_type == "GATING_CHECK":
                try:
                    d = json.loads(row['details'])
                    m = d.get('metrics', {})
                    if m:
                        details_html = f"<br><span style='color: #94A3B8; font-size: 0.85em;'>Latency: {m.get('total_latency_ms', 0)}ms total | {m.get('llm_latency_ms', 0)}ms LLM | {m.get('gating_latency_ms', 0)}ms Gating</span>"
                except:
                    pass
                    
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


# --- VIEW: AGENT PASSPORT ---
elif view_mode == "Agent Passport View":
    st.title("Agent Passport (Trust Ledger)")
    st.markdown("This view demonstrates a central registry for AI agents, establishing cryptographic identity and portable trust across the network.")
    
    col_lookup, col_global = st.columns([1, 2])
    
    with col_lookup:
        st.subheader("Agentic Directory Lookup")
        lookup_agent_id = st.text_input("Enter Agent ID:")
        if st.button("Lookup Agent"):
            if lookup_agent_id:
                try:
                    dir_res = requests.get(f"{api_base}/directory/agent/{lookup_agent_id}")
                    if dir_res.status_code == 200:
                        st.json(dir_res.json())
                    else:
                        st.error("Agent not found in registry.")
                except:
                    st.error("API Connection Error.")
                    
    with col_global:
        st.subheader("Global Network Reputation")
        if os.path.exists(DB_PATH):
            conn = sqlite3.connect(DB_PATH)
            passports = pd.read_sql_query("SELECT * FROM agent_passport", conn)
            identities = pd.read_sql_query("SELECT * FROM agent_identities", conn)
            configs = pd.read_sql_query("SELECT merchant_id, network_trust_weight, network_trust_enabled FROM merchant_config", conn)
            conn.close()
            
            if passports.empty:
                st.info("No agents registered in the global passport ledger.")
            else:
                st.dataframe(passports, hide_index=True)
                
            st.divider()
            st.subheader("Merchant-Local Trust Context")
            if not identities.empty:
                merged = pd.merge(identities, configs, on="merchant_id", how="left")
                st.dataframe(merged, hide_index=True)
                st.info("**Effective Trust Formula:** (Network Score * Network Weight) + (Local Score * (1 - Network Weight))")
            else:
                st.info("No local merchant identities found.")
        else:
            st.warning("Database unavailable.")
