import requests
import uuid
import json
import statistics
import os

def simulate_conversation(mode: str, opener: str) -> dict:
    session_id = f"sim_{mode}_{uuid.uuid4().hex[:8]}"
    
    api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
    resp = requests.post(
        f"{api_base}/chat",
        headers={"X-Merchant-Key": "sk_test_merchant_a"},
        json={"query": opener, "session_id": session_id, "merchant_id": "merchant_a", "mode": mode, "actor_type": "ai_buyer"}
    )
    
    if resp.status_code != 200:
        return {"skus": [], "value": 0}
        
    data = resp.json()
    items = data.get("cart_items", [])
    value = sum(i.get("price_inr", 0) for i in items)
    
    return {"skus": [i["id"] for i in items], "value": value}

def run_metrics(batches=5, per_batch=3):
    print("=== Running Growth Metrics Simulation (High Rigor) ===")
    
    openers = [
        "I need a POS device for my store.",
        "What hardware can I use to accept in-store payments?",
        "Looking for a payment terminal."
    ]
    
    baseline_revenues = []
    baseline_attaches = []
    
    upsell_revenues = []
    upsell_attaches = []
    
    for batch in range(batches):
        print(f"Running Batch {batch + 1}/{batches}...")
        b_rev = 0
        b_att = 0
        u_rev = 0
        u_att = 0
        
        for i in range(per_batch):
            import time
            print(f"  Conversation {i+1}/{per_batch}...")
            time.sleep(20)
            opener = openers[i % len(openers)]
            b = simulate_conversation("baseline", opener)
            b_rev += b["value"]
            if len(b["skus"]) > 1: b_att += 1
            
            time.sleep(10)
            
            u = simulate_conversation("upsell", opener)
            u_rev += u["value"]
            if len(u["skus"]) > 1: u_att += 1
            
        baseline_revenues.append(b_rev / per_batch)
        baseline_attaches.append(b_att / per_batch)
        
        upsell_revenues.append(u_rev / per_batch)
        upsell_attaches.append(u_att / per_batch)
            
    b_rev_mean = statistics.mean(baseline_revenues)
    b_rev_var = statistics.variance(baseline_revenues) if batches > 1 else 0
    u_rev_mean = statistics.mean(upsell_revenues)
    u_rev_var = statistics.variance(upsell_revenues) if batches > 1 else 0
    
    report = {
        "runs": batches,
        "conversations_per_run": per_batch,
        "baseline": {
            "avg_cart_value": b_rev_mean,
            "variance": b_rev_var,
            "avg_attach_rate": statistics.mean(baseline_attaches)
        },
        "upsell": {
            "avg_cart_value": u_rev_mean,
            "variance": u_rev_var,
            "avg_attach_rate": statistics.mean(upsell_attaches)
        }
    }
    
    with open("growth_metrics_report.json", "w") as f:
        json.dump(report, f, indent=4)
        
    print("\n=== RESULTS ===")
    print(f"BASELINE: Avg Value: INR {b_rev_mean:.2f} (Var: {b_rev_var:.2f}) | Attach Rate: {report['baseline']['avg_attach_rate']*100:.1f}%")
    print(f"UPSELL:   Avg Value: INR {u_rev_mean:.2f} (Var: {u_rev_var:.2f}) | Attach Rate: {report['upsell']['avg_attach_rate']*100:.1f}%")
    print("Report saved to growth_metrics_report.json")

if __name__ == "__main__":
    run_metrics()
