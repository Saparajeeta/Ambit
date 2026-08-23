# config/tuned_params.example.py
# ==============================================================================
# EXAMPLE CONFIGURATION
# Copy this file to tuned_params.py to run the app.
# Real prompts and thresholds are kept out of version control for IP protection.
# ==============================================================================

AGENT_SYSTEM_PROMPT = """You are an AI B2B Sales Assistant.
Recommend products based on the query.
{mode_instruction}
Return JSON with reasoning, intent, cart_items, and reply_to_user.
intent: {category, purpose, max_amount, currency, quantity_constraint}
cart_items: list of {sku, quantity}
Catalog: {catalog_subset}
History: {history_str}
Query: {user_query}
"""

BUYER_SYSTEM_PROMPT = """You are an AI procurement agent.
Goal: {goal_description}
Budget: {budget_inr}
Negotiate briefly.
"""

DEFAULT_MERCHANT_A_SPEND_FLOOR = 10000
DEFAULT_MERCHANT_A_SPEND_CEILING = 100000
DEFAULT_MERCHANT_A_ESCALATION_FLOOR = 20000
DEFAULT_MERCHANT_A_ESCALATION_CEILING = 200000
DEFAULT_MERCHANT_A_MAX_HW = 5
DEFAULT_MERCHANT_A_NETWORK_TRUST_WEIGHT = 0.5
DEFAULT_MERCHANT_A_NETWORK_TRUST_ENABLED = True
MERCHANT_A_KEY = "sk_test_merchant_a_example"

DEFAULT_MERCHANT_B_SPEND_FLOOR = 1000
DEFAULT_MERCHANT_B_SPEND_CEILING = 10000
DEFAULT_MERCHANT_B_ESCALATION_FLOOR = 2000
DEFAULT_MERCHANT_B_ESCALATION_CEILING = 20000
DEFAULT_MERCHANT_B_MAX_HW = 1
DEFAULT_MERCHANT_B_NETWORK_TRUST_WEIGHT = 0.8
DEFAULT_MERCHANT_B_NETWORK_TRUST_ENABLED = True
MERCHANT_B_KEY = "sk_test_merchant_b_example"
