import uuid
import json
import statistics
import os
from fastapi.testclient import TestClient
from main import app

client = TestClient(app)

def simulate_conversation(mode: str, opener: str) -> dict:
    session_id = f"sim_{mode}_{uuid.uuid4().hex[:8]}"
    
    resp = client.post(
        "/chat",
        headers={"X-Merchant-Key": "sk_test_merchant_a"},
        json={"query": opener, "session_id": session_id, "merchant_id": "merchant_a", "mode": mode, "actor_type": "ai_buyer"}
    )
    
    if resp.status_code != 200:
        print(f"    [ERR] API HTTP {resp.status_code}: {resp.text}")
        return {"skus": [], "value": 0, "approved": False}
        
    data = resp.json()
    items = data.get("cart_items", [])
    if not items:
        with open("agent_debug.log", "a") as f:
            f.write(f"Agent Reply ({mode}): {data.get('agent_reply', '')}\n")
            f.write(f"Reasoning: {data.get('reasoning', '')}\n\n")
    value = sum(i.get("line_total", i.get("price_inr", 0)) for i in items)
    
    if not data.get("gating_passed", False):
        print(f"    [FAIL] Gating Failed. Reason: {data.get('gating_reason')}")
        
    return {"skus": [i.get("sku", i.get("id")) for i in items], "value": value, "approved": data.get("gating_passed", False)}

def run_metrics(batches=5, per_batch=3):
    print("=== Running Growth Metrics (Synthetic Controlled Experiment) ===")
    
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
            time.sleep(2) # reduced sleep for faster synthetic test
            opener = openers[i % len(openers)]
            b = simulate_conversation("baseline", opener)
            b_rev += b["value"]
            if len(b["skus"]) > 1: b_att += 1
            
            time.sleep(2)
            
            u = simulate_conversation("upsell", opener)
            u_rev += u["value"]
            if len(u["skus"]) > 1: u_att += 1
            if not u["approved"]:
                print(f"    [WARN] Upsell cart was NOT approved (PENDING or BLOCKED).")
            
        baseline_revenues.append(b_rev / per_batch)
        baseline_attaches.append(b_att / per_batch)
        
        upsell_revenues.append(u_rev / per_batch)
        upsell_attaches.append(u_att / per_batch)
            
    b_rev_mean = statistics.mean(baseline_revenues)
    b_rev_var = statistics.variance(baseline_revenues) if batches > 1 else 0
    u_rev_mean = statistics.mean(upsell_revenues)
    u_rev_var = statistics.variance(upsell_revenues) if batches > 1 else 0
    
    report = {
        "title": "Synthetic Controlled Experiment: Agentic Upsell",
        "limitations_statement": "Directional prototype result; synthetic sessions. Not evidence of production causal uplift or statistical significance.",
        "sample_size": batches * per_batch * 2, # Total sessions
        "metrics": {
            "average_cart_value": {
                "definition": "Mean total value of completed carts (INR).",
                "calculation_method": "Average of line_total sum per session.",
                "baseline_value": b_rev_mean,
                "treatment_value": u_rev_mean,
                "observed_difference": u_rev_mean - b_rev_mean,
                "variance": {"baseline": b_rev_var, "treatment": u_rev_var}
            },
            "attach_rate": {
                "definition": "Percentage of sessions containing >1 unique item.",
                "calculation_method": "Count of multi-item carts / Total carts.",
                "baseline_value": statistics.mean(baseline_attaches),
                "treatment_value": statistics.mean(upsell_attaches),
                "observed_difference": statistics.mean(upsell_attaches) - statistics.mean(baseline_attaches)
            }
        }
    }
    
    with open("growth_metrics_report.json", "w") as f:
        json.dump(report, f, indent=4)
        
    print("\n=== RESULTS ===")
    print(f"BASELINE: Avg Value: INR {b_rev_mean:.2f} | Attach Rate: {report['metrics']['attach_rate']['baseline_value']*100:.1f}%")
    print(f"UPSELL:   Avg Value: INR {u_rev_mean:.2f} | Attach Rate: {report['metrics']['attach_rate']['treatment_value']*100:.1f}%")
    print("Report saved to growth_metrics_report.json")

if __name__ == "__main__":
    run_metrics(batches=2, per_batch=2) # Reduced for faster execution in sandbox
