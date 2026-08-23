import json
import os
from typing import Dict, Any

CATALOG_PATH = os.path.join(os.path.dirname(os.path.dirname(__file__)), "catalog", "catalog.json")

def calculate_agent_readiness(merchant_id: str) -> Dict[str, Any]:
    """
    Computes a simple structural heuristic score for agent readiness based on catalog completeness.
    NOTE: These sub-scores use structural heuristics (e.g. description length), not semantic or ML-based quality analysis.
    """
    if not os.path.exists(CATALOG_PATH):
        return {"error": "Catalog not found"}
        
    with open(CATALOG_PATH, "r") as f:
        catalog = json.load(f)
        
    merchant_items = [item for item in catalog if item.get("merchant_id") == merchant_id]
    
    if not merchant_items:
        return {
            "merchant_id": merchant_id,
            "overall_readiness_score": 0.0,
            "breakdown": {
                "metadata_completeness": 0.0,
                "inventory_freshness": 0.0,
                "purchasability": 0.0,
                "category_tagging": 0.0
            },
            "item_count": 0,
            "note": "Readiness sub-scores use simple structural heuristics, not semantic quality analysis."
        }
        
    total_items = len(merchant_items)
    
    meta_complete = sum(1 for item in merchant_items if len(item.get("description", "")) > 10)
    inventory_present = sum(1 for item in merchant_items if "stock_quantity" in item and item["stock_quantity"] >= 0)
    purchasable_count = sum(1 for item in merchant_items if item.get("purchasable") is True)
    category_tagged = sum(1 for item in merchant_items if item.get("category", "").strip() != "")
    
    pct_meta = (meta_complete / total_items) * 100
    pct_inv = (inventory_present / total_items) * 100
    pct_purch = (purchasable_count / total_items) * 100
    pct_cat = (category_tagged / total_items) * 100
    
    overall = (pct_meta + pct_inv + pct_purch + pct_cat) / 4
    
    return {
        "merchant_id": merchant_id,
        "overall_readiness_score": round(overall, 1),
        "breakdown": {
            "metadata_completeness": round(pct_meta, 1),
            "inventory_freshness": round(pct_inv, 1),
            "purchasability": round(pct_purch, 1),
            "category_tagging": round(pct_cat, 1)
        },
        "item_count": total_items,
        "note": "Readiness sub-scores use simple structural heuristics, not semantic quality analysis."
    }
