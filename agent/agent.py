# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

import os
import json
from google import genai
from google.genai import types
from typing import List, Dict, Any

from catalog.vector_store import query_catalog

CATALOG_PATH = os.path.join(os.path.dirname(__file__), '..', 'catalog', 'catalog.json')

def load_catalog() -> List[Dict]:
    with open(CATALOG_PATH, 'r') as f:
        return json.load(f)

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    return genai.Client(api_key=api_key)

def process_request(user_query: str, merchant_id: str = "merchant_a", history: List[Dict[str, str]] = None, mode: str = "upsell", session_id: str = "") -> Dict[str, Any]:
    """
    Takes user query, returns a dict with:
    - reasoning: str
    - intent: dict
    - cart_items: list of dict {sku, quantity}
    - reply_to_user: str
    """
    if mode == "replay":
        fixture_path = os.path.join(os.path.dirname(__file__), '..', 'fixtures', 'replay_transcripts.json')
        if os.path.exists(fixture_path):
            with open(fixture_path, 'r') as f:
                transcripts = json.load(f)
            
            turn_index = len(history) // 2 if history else 0
            transcript_key = "replay_session_a" if merchant_id == "merchant_a" else "replay_session_b"
            session_transcript = transcripts.get(transcript_key, [])
            if turn_index < len(session_transcript):
                return session_transcript[turn_index]
            else:
                return {
                    "reasoning": "Replay fixture exhausted.",
                    "intent": {"category": "none", "purpose": "exhausted", "max_amount": 0, "currency": "INR", "quantity_constraint": "none"},
                    "cart_items": [],
                    "reply_to_user": "Replay mode finished."
                }

    # Use RAG to fetch context. For baseline, we strictly restrict to top 2 items for precision.
    # For upsell, we fetch top 5 items to give the agent a wider candidate pool to cross-sell from.
    k_val = 5 if mode == "upsell" else 2
    catalog_subset = query_catalog(user_query, merchant_id=merchant_id, n_results=k_val)
    client = get_gemini_client()
    
    if not client:
        return {
            "reasoning": "Failed to initialize Gemini API (missing key).",
            "intent": {"category": "none", "purpose": "error", "max_amount": 0, "currency": "INR", "quantity_constraint": "none"},
            "cart_items": [],
            "reply_to_user": "I am currently unavailable due to missing configuration."
        }
    
    # Format the chat history
    history_str = ""
    if history:
        history_str = "Conversation History:\n"
        for msg in history:
            history_str += f"{msg['role'].capitalize()}: {msg['content']}\n"
    
    try:
        from config.tuned_params import AGENT_SYSTEM_PROMPT
    except ImportError:
        from config.tuned_params_example import AGENT_SYSTEM_PROMPT
    
    mode_instruction = '[BASELINE MODE]: Fulfill the literal request ONLY. Do not suggest or upsell any additional products.' if mode == 'baseline' else '[UPSELL MODE]: Actively suggest complementary products from the catalog to increase the cart size.'
    
    prompt = AGENT_SYSTEM_PROMPT.format(
        mode_instruction=mode_instruction,
        catalog_subset=json.dumps(catalog_subset, indent=2),
        history_str=history_str,
        user_query=user_query
    )
    import concurrent.futures
    
    def call_gemini():
        import time
        import re
        max_retries = 5
        for attempt in range(max_retries):
            try:
                response = client.models.generate_content(
                    model='gemini-3.6-flash',
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)
                    )
                )
                return json.loads(response.text)
            except Exception as e:
                err_str = str(e)
                if '429' in err_str or 'ResourceExhausted' in err_str or '503' in err_str or 'UNAVAILABLE' in err_str:
                    if attempt == max_retries - 1:
                        raise e
                    
                    delay = (2 ** attempt) * 5  # default backoff
                    match = re.search(r'Please retry in ([\d\.]+)s', err_str)
                    if match:
                        delay = float(match.group(1)) + 1.0  # pad with 1s
                    
                    print(f"    [WARN] Rate limited. Retrying in {delay:.1f}s (Attempt {attempt+1}/{max_retries})")
                    time.sleep(delay)
                else:
                    raise e

    try:
        executor = concurrent.futures.ThreadPoolExecutor()
        future = executor.submit(call_gemini)
        result = future.result(timeout=180.0)
        return result
    except concurrent.futures.TimeoutError:
        return {
            "reasoning": "Gemini API timed out after 180 seconds.",
            "intent": {"category": "none", "purpose": "timeout", "max_amount": 0, "currency": "INR", "quantity_constraint": "none"},
            "cart_items": [],
            "reply_to_user": "I'm sorry, I'm experiencing some network delays right now. Please try again."
        }
    except Exception as e:
        import traceback
        err_msg = traceback.format_exc()
        print(f"[ERROR] Gemini Call Failed: {err_msg}")
        return {
            "reasoning": "Exception occurred during Gemini call. See console for details.",
            "intent": {"category": "none", "purpose": "error", "max_amount": 0, "currency": "INR", "quantity_constraint": "none"},
            "cart_items": [],
            "reply_to_user": "I'm sorry, I encountered an internal issue and couldn't process that properly. Please try again."
        }

def get_items_from_cart_request(cart_request: List[Dict]) -> List[Dict]:
    catalog = load_catalog()
    sku_to_item = {item["id"]: item for item in catalog}
    result = []
    for req_item in cart_request:
        sku = req_item.get("sku")
        if not sku:
            continue
            
        qty = req_item.get("quantity", 1)
        if sku in sku_to_item:
            cat_item = sku_to_item[sku]
            unit_price = cat_item.get("price_inr", 0)
            
            # Reconstruct item safely
            new_item = {
                "sku": sku,
                "quantity": qty,
                "unit_price": unit_price,
                "line_total": unit_price * qty,
                "currency": cat_item.get("currency", "INR"),
                "name": cat_item.get("name", "Unknown"),
                "category": cat_item.get("category", "unknown"),
                # BACKWARD COMPATIBILITY ALIASES
                "id": sku,
                "price_inr": unit_price * qty
            }
            result.append(new_item)
    return result
