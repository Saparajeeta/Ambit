import streamlit as st
import sqlite3
import pandas as pd
import json
import os
import requests
import uuid
import altair as alt
import sys
import time
from dotenv import load_dotenv

# Add parent directory to path so we can import modules
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

try:
    from config.tuned_params import MERCHANT_A_KEY, MERCHANT_B_KEY
except ImportError:
    from config.tuned_params_example import MERCHANT_A_KEY, MERCHANT_B_KEY

from audit.analytics import (
    get_commerce_overview, get_agent_funnel, get_recommendation_intelligence,
    get_trust_metrics, get_approval_metrics, get_liability_summary
)

load_dotenv(override=True)

st.set_page_config(page_title="Ambit Agentic Commerce", layout="wide", initial_sidebar_state="expanded")

# --- CUSTOM CSS (Premium Fintech) ---
st.markdown("""
<style>
    .stApp { font-family: 'Inter', system-ui, sans-serif; }
    h1, h2, h3, h4, h5, h6 { font-weight: 600 !important; color: #0B1F3A; }
    
    .metric-card {
        background: var(--secondary-background-color);
        border: 1px solid rgba(128,128,128,0.2);
        border-radius: 8px;
        padding: 16px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
    }
    
    .audit-card {
        background: var(--secondary-background-color);
        color: var(--text-color);
        border-radius: 12px;
        padding: 16px;
        margin-bottom: 12px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.05);
        border: 1px solid rgba(128,128,128,0.2);
        border-left: 4px solid #94A3B8;
    }
    .audit-card.approved { border-left-color: #16A34A; }
    .audit-card.blocked { border-left-color: #DC2626; }
    .audit-card.pending { border-left-color: #F59E0B; }
    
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
        background-color: var(--secondary-background-color);
        color: var(--text-color);
        padding: 12px;
        border-radius: 12px 12px 12px 0;
        margin: 8px 20% 8px 0;
        border: 1px solid rgba(128,128,128,0.2);
        box-shadow: 0 1px 4px rgba(0,0,0,0.05);
    }
</style>
""", unsafe_allow_html=True)

api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
DB_PATH = os.path.join(os.path.dirname(__file__), '..', 'audit_logs_v2.db')

# --- SIDEBAR ---
with st.sidebar:
    st.image("https://razorpay.com/assets/razorpay-logo.svg", width=150)
    st.title("Ambit")
    st.markdown("Trust infrastructure for agentic commerce.")
    st.divider()
    
    page = st.radio("Navigation", ["Commerce", "Growth", "Trust", "Merchant", "Operations", "Wind Tunnel"])
    st.divider()
    
    selected_merchant = st.selectbox("Active Merchant", ["merchant_a", "merchant_b"], help="Switch context")
    
    if "current_merchant" not in st.session_state or st.session_state.current_merchant != selected_merchant:
        st.session_state.session_id = str(uuid.uuid4())
        st.session_state.current_merchant = selected_merchant
        st.session_state.chat_history = []
        st.session_state.agent_id = f"demo_agent_{uuid.uuid4().hex[:4]}"
        st.session_state.last_payment_url = None
        st.session_state.last_payment_link_url = None
        
        # Auto-issue a mandate for the generated demo agent so it can checkout
        try:
            admin_token = os.environ.get("ADMIN_TOKEN", "")
            if admin_token:
                requests.post(
                    f"{api_base}/admin/mandates/issue",
                    headers={"X-Admin-Token": admin_token},
                    json={
                        "agent_id": st.session_state.agent_id,
                        "merchant_id": selected_merchant,
                        "allowed_categories": ["hardware", "software_subscription", "service", "banking"],
                        "max_spend_inr": 100000,
                        "expires_in_hours": 720
                    }
                )
        except Exception as e:
            print(f"Failed to auto-issue mandate: {e}")

        
    # Hidden Demo Tools
    if st.checkbox("Show Demo Controls", value=False):
        st.session_state.agent_id = st.text_input("Active Agent ID", value=st.session_state.agent_id)
        
        st.markdown("---")
        st.markdown("**Admin Controls**")
        admin_token_input = st.text_input("Admin Token", type="password", help="Required to reset database")
        
        if st.button("Reset DB"):
            if not admin_token_input:
                st.error("Please enter the Admin Token.")
            else:
                resp = requests.post(f"{api_base}/admin/reset", headers={"X-Admin-Token": admin_token_input}, json={"confirmation": "RESET"})
                if resp.status_code == 200:
                    st.success("Database reset successfully.")
                    st.session_state.chat_history = []
                    time.sleep(1)
                    st.rerun()
                else:
                    st.error("Unauthorized: Invalid Admin Token.")

# --- COMMERCE ---
if page == "Commerce":
    st.title("Commerce Overview")
    
    overview = get_commerce_overview(selected_merchant)
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Agent Sessions", overview["total_sessions"])
    col2.metric("Checkout Attempts", overview["checkout_attempts"])
    col3.metric("Approved Checkouts", overview["approved"])
    col4.metric("Agent-Attributed Value", f"₹{overview['agent_attributed_gmv']:,.2f}")
    
    st.divider()
    st.subheader("Agent Checkout")
    st.markdown("Experience the agentic checkout loop. AI proposes, Ambit verifies and authorizes, Razorpay processes.")
    
    col_chat, col_context = st.columns([6, 4])
    
    with col_chat:
        for msg in st.session_state.chat_history:
            if msg["role"] == "user":
                st.markdown(f'<div class="chat-bubble-user">{msg["content"]}</div>', unsafe_allow_html=True)
            else:
                st.markdown(f'<div class="chat-bubble-agent">{msg["content"]}</div>', unsafe_allow_html=True)
                
        user_query = st.chat_input("E.g. 'I am opening a retail store and need a POS.'")
        if user_query:
            st.session_state.chat_history.append({"role": "user", "content": user_query})
            st.rerun()

    if len(st.session_state.chat_history) > 0 and st.session_state.chat_history[-1]["role"] == "user":
        user_query = st.session_state.chat_history[-1]["content"]
        with col_context:
            with st.spinner("Authorizing..."):
                try:
                    merchant_key = MERCHANT_A_KEY if selected_merchant == "merchant_a" else MERCHANT_B_KEY
                    res = requests.post(
                        f"{api_base}/chat",
                        headers={"X-Merchant-Key": merchant_key},
                        json={
                            "session_id": st.session_state.session_id, 
                            "query": user_query,
                            "merchant_id": selected_merchant,
                            "agent_id": st.session_state.agent_id
                        }
                    )
                    if res.status_code == 200:
                        data = res.json()
                        st.session_state.chat_history.append({"role": "agent", "content": data.get("agent_reply")})
                        for k in ["intent", "cart_items", "decision_trace", "payment_link_url", "gating_passed", "gating_reason"]:
                            st.session_state[f"last_{k}"] = data.get(k)
                        st.rerun()
                    else:
                        st.error("Agent temporarily unavailable. Your transaction was not affected.")
                except Exception:
                    st.error("Agent temporarily unavailable. Your transaction was not affected.")

    with col_context:
        if "last_decision_trace" in st.session_state and st.session_state.last_decision_trace:
            st.subheader("Transaction Review")
            
            passed = st.session_state.last_gating_passed
            reason = st.session_state.last_gating_reason
            
            # Translate technical trace to merchant decision
            trace = st.session_state.last_decision_trace
            is_blocked = any("[FAIL]" in t or ("Risk" in t and "CRITICAL" in t) for t in trace)
            is_pending = any("Pending" in t or "Approval forced" in t for t in trace)
            
            decision = "APPROVED"
            if is_blocked: decision = "BLOCKED"
            elif is_pending: decision = "PENDING APPROVAL"
            
            if decision == "APPROVED":
                st.success("✓ Identity Verified\n\n✓ Within Limit\n\n✓ Intent Matches\n\n✓ Price Verified\n\n✓ Allowed by Policy\n\n**DECISION: APPROVED**")
            elif decision == "BLOCKED":
                st.error(f"**TRANSACTION BLOCKED**\n\n{reason}")
            else:
                st.warning(f"**PENDING APPROVAL**\n\n{reason}\n\nRoute: Operations > Approvals")

            if getattr(st.session_state, "last_payment_link_url", None) and decision == "APPROVED":
                st.markdown(f"<br><strong>PAYMENT READY</strong><br>Status: Link Created (Razorpay Test Environment)", unsafe_allow_html=True)
                st.markdown(f"<a href='{st.session_state.last_payment_link_url}' target='_blank' class='payment-btn'>Complete Payment</a>", unsafe_allow_html=True)
                
            with st.expander("View Technical Details"):
                st.json(st.session_state.last_intent)
                for t in trace:
                    st.write(t)

# --- WIND TUNNEL ---
elif page == "Wind Tunnel":
    st.title("Catalog Wind Tunnel (Growth)")
    st.markdown("Directional A/B simulation: testing AI-rewritten product listings with synthetic AI buyers.")
    
    report_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "eval_reports", "wind_tunnel_report.json")
    if os.path.exists(report_path):
        with open(report_path, "r") as f:
            report = json.load(f)
            
        st.warning(f"**Disclaimer:** {report['summary']}")
        
        st.subheader(f"SKU: `{report['sku']}`")
        
        col1, col2 = st.columns(2)
        with col1:
            st.markdown("#### Baseline (Original)")
            st.info(report['original_description'])
            st.metric("Avg Cart Value", f"₹{report['baseline_metrics']['average_cart_value']:.2f}")
            st.metric("Attach Rate", f"{report['baseline_metrics']['attach_rate']*100:.1f}%")
            st.metric("Conversion Rate", f"{report['baseline_metrics']['conversion_rate']*100:.1f}%")
            
        with col2:
            st.markdown("#### Variant (AI-Rewritten)")
            st.success(report['variant_description'])
            st.metric("Avg Cart Value", f"₹{report['variant_metrics']['average_cart_value']:.2f}", delta=f"₹{report['variant_metrics']['average_cart_value'] - report['baseline_metrics']['average_cart_value']:.2f}")
            st.metric("Attach Rate", f"{report['variant_metrics']['attach_rate']*100:.1f}%", delta=f"{(report['variant_metrics']['attach_rate'] - report['baseline_metrics']['attach_rate'])*100:.1f}%")
            st.metric("Conversion Rate", f"{report['variant_metrics']['conversion_rate']*100:.1f}%", delta=f"{(report['variant_metrics']['conversion_rate'] - report['baseline_metrics']['conversion_rate'])*100:.1f}%")
            
        st.caption(f"Tested with {report['sessions_per_variant']} synthetic buyer sessions per variant ({report['total_sessions']} total).")
    else:
        st.info("No Wind Tunnel experiment has been run yet. Run `eval/wind_tunnel.py` to generate the report.")

# --- GROWTH ---
elif page == "Growth":
    st.title("AI Growth")
    st.markdown("Measure how safe agent autonomy drives commerce outcomes.")
    
    funnel = get_agent_funnel(selected_merchant)
    
    st.subheader("Commerce Funnel (Live Data)")
    st.caption("Based on actual recorded events in the Ambit environment.")
    
    df_funnel = pd.DataFrame({
        "Stage": ["Agent Sessions", "Product Discovery", "Recommendations", "Checkout", "Payment"],
        "Count": [funnel["sessions"], funnel["discovery"], funnel["recommendations"], funnel["checkout"], funnel["payment"]]
    })
    bar = alt.Chart(df_funnel).mark_bar(color="#2B6FF0").encode(
        x=alt.X('Count:Q'),
        y=alt.Y('Stage:N', sort=None)
    ).properties(height=250)
    st.altair_chart(bar, use_container_width=True)
    
    st.divider()
    
    st.subheader("Recommendation Intelligence")
    recs = get_recommendation_intelligence(selected_merchant)
    if recs:
        st.dataframe(pd.DataFrame(recs))
    else:
        st.info("Insufficient data. Run agent sessions to generate recommendations.")
        
    st.divider()
    
    st.subheader("Experiments (Synthetic Evaluation Data)")
    try:
        with open(os.path.join(os.path.dirname(__file__), '..', 'growth_metrics_report.json'), 'r') as f:
            exp = json.load(f)
            st.caption(exp.get("limitations_statement", "Directional prototype result."))
            st.write(f"**Sample Size:** {exp.get('sample_size', 0)} sessions")
            for k, v in exp.get("metrics", {}).items():
                col1, col2 = st.columns(2)
                col1.metric(k.replace('_', ' ').title(), f"{v.get('treatment_value', 0):.2f}", f"{v.get('observed_difference', 0):.2f} vs Baseline")
                col2.write(f"**Definition:** {v.get('definition', '')}\n\n**Calculation:** {v.get('calculation_method', '')}")
    except:
        st.info("No synthetic experiment data found. Run `python growth_metrics.py`.")

# --- TRUST ---
elif page == "Trust":
    st.title("Trust Infrastructure")
    
    st.subheader("Agent Passport")
    st.markdown("Identity, authority, and capabilities for AI agents across the network.")
    
    agent_id = st.text_input("Lookup Agent ID", value=st.session_state.agent_id)
    if agent_id:
        try:
            dir_res = requests.get(f"{api_base}/directory/agent/{agent_id}")
            if dir_res.status_code == 200:
                data = dir_res.json()
                st.success("IDENTITY: ✓ Verified")
                st.write(f"**Agent Name:** {data.get('agent_name', 'Unknown')}")
                st.write("**CAPABILITIES:** Purchase, Cart Creation")
                st.write("**STATUS:** Authorized")
            else:
                st.error("UNKNOWN AGENT")
                st.write("**Identity:** Not verified")
                st.write("**Autonomous Checkout:** Unavailable")
                st.write("**Required Action:** Register agent or request merchant approval.")
        except:
            st.error("Registry offline.")
            
    st.divider()
    st.subheader("Trust Ledger Metrics")
    metrics = get_trust_metrics(selected_merchant)
    col1, col2 = st.columns(2)
    col1.metric("Global Verified Agents", metrics["total_verified_agents"])
    col2.metric("Avg Network Trust Score", f"{metrics['avg_network_trust']}/100")

# --- MERCHANT ---
elif page == "Merchant":
    st.title("Merchant Readiness")
    st.markdown("Agent Commerce Readiness based on catalog and commerce-structure checks.")
    
    try:
        r_res = requests.get(f"{api_base}/merchant/{selected_merchant}/readiness")
        if r_res.status_code == 200:
            r_data = r_res.json()
            score = r_data.get('overall_readiness_score', 0)
            st.metric("Readiness Score", f"{score}/100")
            
            st.subheader("Top Actions")
            bd = r_data.get('breakdown', {})
            for k, v in bd.items():
                if v < 100:
                    st.warning(f"**{k.replace('_', ' ').title()}:** {100-v}% of catalog requires attention.")
        else:
            st.warning("Readiness score unavailable.")
    except:
        st.warning("API offline.")

# --- OPERATIONS ---
elif page == "Operations":
    st.title("Operations & Approvals")
    
    app_metrics = get_approval_metrics(selected_merchant)
    c1, c2, c3 = st.columns(3)
    c1.metric("Pending Approvals", app_metrics.get("PENDING", 0))
    c2.metric("Approved", app_metrics.get("APPROVED", 0))
    c3.metric("Rejected", app_metrics.get("REJECTED", 0))
    
    st.subheader("Approval Queue")
    admin_token_approvals = st.text_input("Admin Token (For Approvals)", type="password", key="approvals_admin_token")
    admin_headers = {"x-admin-token": admin_token_approvals}
    try:
        pend_res = requests.get(f"{api_base}/admin/pending-approvals", headers=admin_headers, params={"merchant_id": selected_merchant})
        if pend_res.status_code == 200:
            approvals = pend_res.json().get("approvals", [])
            if not approvals:
                st.info("No pending approvals.")
            else:
                for apprv in approvals:
                    st.markdown(f"**ID:** `{apprv['approval_id']}` | **Amount:** ₹{apprv['amount']}")
                    col_a, col_b = st.columns([2, 10])
                    with col_a:
                        if st.button("Approve", key=f"app_{apprv['approval_id']}"):
                            requests.post(f"{api_base}/admin/approve/{apprv['approval_id']}", headers=admin_headers)
                            st.rerun()
                    with col_b:
                        if st.button("Reject", key=f"rej_{apprv['approval_id']}"):
                            requests.post(f"{api_base}/admin/reject/{apprv['approval_id']}", headers=admin_headers)
                            st.rerun()
                    st.divider()
    except Exception:
        st.error("Provide a valid Admin token to view approvals.")
        
    st.divider()
    st.subheader("Liability Attribution Ledger")
    st.markdown("*In a dispute, this shows who bore responsibility for an agent-initiated transaction, and why. This aligns with public industry positions (e.g., Razorpay, Visa, Amex) that agentic shopping doesn't fundamentally change underlying commercial liability rules.*")
    
    liability_data = get_liability_summary(selected_merchant)
    if any(liability_data.values()):
        import pandas as pd
        ldf = pd.DataFrame(list(liability_data.items()), columns=["Category", "Count"])
        st.bar_chart(ldf.set_index("Category"))
    else:
        st.info("No approved transactions available for liability attribution.")
        
    st.divider()
    st.subheader("Audit Trail (Live Data)")
    if os.path.exists(DB_PATH):
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql_query("SELECT timestamp, actor_type, event_type, status, reason FROM logs WHERE merchant_id = ? ORDER BY id DESC LIMIT 50", conn, params=(selected_merchant,))
        conn.close()
        st.dataframe(df, use_container_width=True)
