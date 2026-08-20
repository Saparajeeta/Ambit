import os
import json
import google.generativeai as genai
from typing import List, Dict, Any

CATALOG_PATH = os.path.join(os.path.dirname(__file__), '..', 'catalog', 'catalog.json')

def load_catalog() -> List[Dict]:
    with open(CATALOG_PATH, 'r') as f:
        return json.load(f)

def get_gemini_model():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    genai.configure(api_key=api_key)
    # Use gemini-1.5-flash for fast responses, using JSON mode
    model = genai.GenerativeModel(
        'gemini-1.5-flash',
        generation_config={"response_mime_type": "application/json"}
    )
    return model

def process_request(user_query: str) -> Dict[str, Any]:
    """
    Takes user query, returns a dict with:
    - reasoning: str
    - cart_skus: list of str
    - reply_to_user: str
    """
    catalog = load_catalog()
    model = get_gemini_model()
    
    if not model:
        return {
            "reasoning": "Failed to initialize Gemini API (missing key).",
            "cart_skus": [],
            "reply_to_user": "I am currently unavailable due to missing configuration."
        }
    
    prompt = f"""
You are an AI shopping assistant for a bounded checkout system.
Your job is to recommend items from the catalog based on the user's query, and build a cart.
You must return your response in strictly valid JSON format with the following keys:
- "reasoning": A clear, step-by-step human-readable explanation of why you chose these items.
- "cart_skus": A list of SKU strings representing the items you want to put in the cart.
- "reply_to_user": A friendly response to the user explaining what you found.

Here is the catalog:
{json.dumps(catalog, indent=2)}

User Query: "{user_query}"
"""
    try:
        response = model.generate_content(prompt)
        result = json.loads(response.text)
        return result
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
