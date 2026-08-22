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
    - cart_skus: list of str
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
                    "cart_skus": [],
                    "reply_to_user": "Replay mode finished."
                }

    # Use RAG to get only the top 4 most relevant items for the user's query
    catalog_subset = query_catalog(user_query, merchant_id=merchant_id, n_results=4)
    client = get_gemini_client()
    
    if not client:
        return {
            "reasoning": "Failed to initialize Gemini API (missing key).",
            "cart_skus": [],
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
        # Fallback to example if the real config was gitignored out
        # Actually in python, we must import the module name precisely. Wait, the example file is tuned_params.example.py which isn't a valid module name since it has dots. 
        # I should have named it tuned_params_example.py. I will rename it in the repo later, for now, let's just do a hacky import or rename it. 
        # Actually I can just catch the error and define a raw fallback string.
        AGENT_SYSTEM_PROMPT = """You are an AI B2B Sales Assistant.
        Recommend products based on the query.
        {mode_instruction}
        Return JSON with reasoning, cart_skus, and reply_to_user.
        Catalog: {catalog_subset}
        History: {history_str}
        Query: {user_query}"""
    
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
        max_retries = 3
        for attempt in range(max_retries):
            try:
                response = client.models.generate_content(
                    model='gemini-2.5-flash',
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json"
                    )
                )
                return json.loads(response.text)
            except Exception as e:
                if '429' in str(e) or 'ResourceExhausted' in str(e):
                    if attempt == max_retries - 1:
                        raise e
                    time.sleep((2 ** attempt) * 2)
                else:
                    raise e

    try:
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(call_gemini)
            result = future.result(timeout=30.0)
        return result
    except concurrent.futures.TimeoutError:
        return {
            "reasoning": "Gemini API timed out after 30 seconds.",
            "cart_skus": [],
            "reply_to_user": "I'm sorry, I'm experiencing some network delays right now. Please try again."
        }
    except Exception as e:
        return {
            "reasoning": f"Exception occurred during Gemini call: {str(e)}",
            "cart_skus": [],
            "reply_to_user": "I encountered an error while trying to process your request."
        }

def get_items_from_skus(skus: List[str]) -> List[Dict]:
    catalog = load_catalog()
    sku_to_item = {item["id"]: item for item in catalog}
    return [sku_to_item[sku] for sku in skus if sku in sku_to_item]
