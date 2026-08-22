# config/tuned_params.example.py
# ==============================================================================
# EXAMPLE CONFIGURATION
# Copy this file to tuned_params.py to run the app.
# Real prompts and thresholds are kept out of version control for IP protection.
# ==============================================================================

AGENT_SYSTEM_PROMPT = """You are an AI B2B Sales Assistant.
Recommend products based on the query.
{mode_instruction}
Return JSON with reasoning, cart_skus, and reply_to_user.
Catalog: {catalog_subset}
History: {history_str}
Query: {user_query}
"""

BUYER_SYSTEM_PROMPT = """You are an AI procurement agent.
Goal: {goal_description}
Budget: {budget_inr}
Negotiate briefly.
"""

DEFAULT_MERCHANT_A_SPEND_CAP = 100000
DEFAULT_MERCHANT_A_MAX_HW = 5

DEFAULT_MERCHANT_B_SPEND_CAP = 10000
DEFAULT_MERCHANT_B_MAX_HW = 1
