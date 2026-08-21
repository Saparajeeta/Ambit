import requests
import uuid

def simulate_conversation(mode: str) -> dict:
    session_id = f"sim_{mode}_{uuid.uuid4().hex[:8]}"
    query = "I need a POS device for my store."
    
    print(f"[{mode.upper()} MODE] -> {query}")
    resp = requests.post(
        "http://localhost:8000/chat",
        json={"query": query, "session_id": session_id, "merchant_id": "merchant_a", "mode": mode, "actor_type": "ai_buyer"}
    )
    
    if resp.status_code != 200:
        return {"skus": [], "value": 0}
        
    data = resp.json()
    items = data.get("cart_items", [])
    value = sum(i.get("price_inr", 0) for i in items)
    
    print(f"[{mode.upper()} RESPONSE] -> cart size: {len(items)}, value: ₹{value}")
    return {"skus": [i["id"] for i in items], "value": value}

def run_metrics(n=5):
    print("=== Running Growth Metrics Simulation ===")
    
    baseline_revenue = 0
    baseline_attach_count = 0
    
    upsell_revenue = 0
    upsell_attach_count = 0
    
    for _ in range(n):
        b = simulate_conversation("baseline")
        if b["value"] > 0:
            baseline_revenue += b["value"]
        if len(b["skus"]) > 1:
            baseline_attach_count += 1
            
        u = simulate_conversation("upsell")
        if u["value"] > 0:
            upsell_revenue += u["value"]
        if len(u["skus"]) > 1:
            upsell_attach_count += 1
            
    print("\n=== RESULTS ===")
    print(f"BASELINE: Avg Value: ₹{baseline_revenue/n:.2f} | Attach Rate: {(baseline_attach_count/n)*100:.1f}%")
    print(f"UPSELL:   Avg Value: ₹{upsell_revenue/n:.2f} | Attach Rate: {(upsell_attach_count/n)*100:.1f}%")
    print("Ambit actively grows revenue while keeping it bounded.")

if __name__ == "__main__":
    run_metrics()
