import os
import json
from google import genai
from google.genai import types
from typing import List, Dict, Any

CATALOG_PATH = os.path.join(os.path.dirname(__file__), '..', 'catalog', 'catalog.json')

def load_catalog() -> List[Dict]:
    with open(CATALOG_PATH, 'r') as f:
        return json.load(f)

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    return genai.Client(api_key=api_key)

def process_request(user_query: str) -> Dict[str, Any]:
    """
    Takes user query, returns a dict with:
    - reasoning: str
    - cart_skus: list of str
    - reply_to_user: str
    """
    catalog = load_catalog()
    client = get_gemini_client()
    
    if not client:
        return {
            "reasoning": "Failed to initialize Gemini API (missing key).",
            "cart_skus": [],
            "reply_to_user": "I am currently unavailable due to missing configuration."
        }
    
    prompt = f"""
You are an AI B2B Sales Assistant for Razorpay's bounded checkout system.
Your job is to recommend Razorpay products, software, and hardware from the catalog based on the merchant's query, and build a cart.
You must return your response in strictly valid JSON format with the following keys:
- "reasoning": A clear, step-by-step human-readable explanation of why you chose these Razorpay products.
- "cart_skus": A list of SKU strings representing the products you want to put in the cart.
- "reply_to_user": A professional, helpful response to the merchant explaining what you found.

Here is the Razorpay B2B product catalog:
{json.dumps(catalog, indent=2)}

Merchant Query: "{user_query}"
"""
    try:
        response = client.models.generate_content(
            model='gemini-2.5-flash',
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json"
            )
        )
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
