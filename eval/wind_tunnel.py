import os
import json
import uuid
import copy
from unittest import mock
from agent.agent import get_gemini_client
from growth_metrics import simulate_conversation

CATALOG_PATH = os.path.join(os.path.dirname(__file__), '..', 'catalog', 'catalog.json')

def load_real_catalog():
    with open(CATALOG_PATH, 'r') as f:
        return json.load(f)

def generate_listing_variant(sku: str) -> str:
    """
    Calls Gemini to rewrite the catalog item's description to be more "agent-legible".
    """
    catalog = load_real_catalog()
    item = next((i for i in catalog if i['id'] == sku), None)
    if not item:
        raise ValueError(f"SKU {sku} not found in catalog.")
        
    client = get_gemini_client()
    if not client:
        raise ValueError("GEMINI_API_KEY not set.")
        
    prompt = f"""
Rewrite the following product description to be highly "agent-legible".
Make the specifications clearer and use explicit use-case/compatibility framing.
Do NOT change the underlying facts, but make it easier for an AI buying agent to parse.

Product Name: {item['name']}
Original Description: {item['description']}

Output ONLY the new description text, nothing else.
"""
    import time
    for attempt in range(5):
        try:
            response = client.models.generate_content(
                model='gemini-3.6-flash',
                contents=prompt,
            )
            return response.text.strip()
        except Exception as e:
            print(f"Gemini API error (attempt {attempt+1}): {e}")
            time.sleep(2 ** attempt)
    raise RuntimeError("Failed to generate variant after multiple attempts.")

def run_wind_tunnel_experiment(sku: str, personas: list, n_sessions_per_variant: int = 10):
    catalog = load_real_catalog()
    
    # Generate variant
    print(f"Generating variant for {sku}...")
    variant_desc = generate_listing_variant(sku)
    
    baseline_item = next(i for i in catalog if i['id'] == sku)
    original_desc = baseline_item['description']
    
    print(f"\nOriginal: {original_desc}")
    print(f"Variant:  {variant_desc}\n")
    
    # Create the variant catalog
    variant_catalog = copy.deepcopy(catalog)
    for i in variant_catalog:
        if i['id'] == sku:
            i['description'] = variant_desc
            
    # Prepare a mock for query_catalog that uses the variant catalog
    def mock_query_catalog(query_text: str, merchant_id: str, n_results: int = 3):
        # Extremely simplistic semantic search mock: just return items matching merchant_id
        # To be accurate enough for the simulation, we'll just return the requested SKU
        # if the query is relevant, or a few items. 
        # Actually, since we only need the variant to be present, we can just use the real query_catalog
        # and then swap the description in the results if the SKU matches.
        from catalog.vector_store import query_catalog as real_query_catalog
        results = real_query_catalog(query_text, merchant_id, n_results)
        for r in results:
            if r['id'] == sku:
                r['description'] = variant_desc
        return results

    def run_simulations(n: int, is_variant: bool):
        total_val = 0
        attaches = 0
        total_conv = 0
        
        # We need to distribute the personas evenly across the n sessions
        for i in range(n):
            persona = personas[i % len(personas)]
            opener = persona['opener'].format(name=baseline_item['name'])
            
            print(f"  Running session {i+1}/{n} ({'Variant' if is_variant else 'Baseline'}) - {persona['name']}")
            
            if is_variant:
                with mock.patch("main.load_catalog", return_value=variant_catalog), \
                     mock.patch("agent.agent.load_catalog", return_value=variant_catalog), \
                     mock.patch("agent.agent.query_catalog", side_effect=mock_query_catalog):
                    res = simulate_conversation("baseline", opener)
            else:
                res = simulate_conversation("baseline", opener)
                
            total_val += res["value"]
            if len(res["skus"]) > 1:
                attaches += 1
            if res["approved"] and len(res["skus"]) > 0:
                total_conv += 1
                
        return {
            "conversion_rate": total_conv / n,
            "average_cart_value": total_val / n,
            "attach_rate": attaches / n
        }
        
    print("Running Baseline...")
    baseline_metrics = run_simulations(n_sessions_per_variant, False)
    
    print("\nRunning Variant...")
    variant_metrics = run_simulations(n_sessions_per_variant, True)
    
    report = {
        "sku": sku,
        "original_description": original_desc,
        "variant_description": variant_desc,
        "sessions_per_variant": n_sessions_per_variant,
        "total_sessions": n_sessions_per_variant * 2,
        "summary": f"Directional prototype result; N={n_sessions_per_variant} synthetic sessions per variant. Not evidence of real-world causal conversion lift or statistical significance.",
        "baseline_metrics": baseline_metrics,
        "variant_metrics": variant_metrics
    }
    
    os.makedirs(os.path.join(os.path.dirname(__file__), '..', 'eval_reports'), exist_ok=True)
    report_path = os.path.join(os.path.dirname(__file__), '..', 'eval_reports', 'wind_tunnel_report.json')
    with open(report_path, "w") as f:
        json.dump(report, f, indent=4)
        
    print(f"\nReport saved to {report_path}")

if __name__ == "__main__":
    personas = [
        {"name": "price_sensitive", "opener": "I'm on a tight budget. What's the cheapest {name} option?"},
        {"name": "quality_first", "opener": "I need the most reliable {name} available, price is not an issue."},
        {"name": "bulk_buyer", "opener": "I'm looking to buy 5 units of {name} for my chain."},
        {"name": "urgent_need", "opener": "I need a {name} immediately, what's in stock?"}
    ]
    
    run_wind_tunnel_experiment("rzp_pos_smart", personas, n_sessions_per_variant=10)
