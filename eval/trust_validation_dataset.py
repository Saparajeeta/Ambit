import json
import os
import sys
import uuid

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from trust.ledger import update_trust_ledger, get_effective_trust_score

def run_eval():
    print("Running Trust Score Predictive Validation...")
    
    # We will simulate 15 trustworthy agents and 15 risky agents
    merchant_id = "merchant_a"
    
    trustworthy_agents = [f"trustworthy_{uuid.uuid4().hex[:8]}" for _ in range(15)]
    risky_agents = [f"risky_{uuid.uuid4().hex[:8]}" for _ in range(15)]
    
    trustworthy_scores = []
    risky_scores = []
    
    for agent in trustworthy_agents:
        # Simulate 10 clean transactions
        for _ in range(10):
            # Amount doesn't strictly matter for trust score increment, just the status
            update_trust_ledger(agent, merchant_id, "CLEAN")
        
        final_score, _ = get_effective_trust_score(agent, merchant_id)
        trustworthy_scores.append(final_score)
        
    for agent in risky_agents:
        # Simulate erratic behavior: 3 clean, 2 blocked, 3 clean, 2 flagged
        for _ in range(3):
            update_trust_ledger(agent, merchant_id, "CLEAN")
        for _ in range(2):
            update_trust_ledger(agent, merchant_id, "BLOCKED")
        for _ in range(3):
            update_trust_ledger(agent, merchant_id, "CLEAN")
        for _ in range(2):
            update_trust_ledger(agent, merchant_id, "FLAGGED")
            
        final_score, _ = get_effective_trust_score(agent, merchant_id)
        risky_scores.append(final_score)
        
    # Compute separation metrics
    mean_trustworthy = sum(trustworthy_scores) / len(trustworthy_scores)
    min_trustworthy = min(trustworthy_scores)
    max_trustworthy = max(trustworthy_scores)
    
    mean_risky = sum(risky_scores) / len(risky_scores)
    min_risky = min(risky_scores)
    max_risky = max(risky_scores)
    
    report = {
        "metrics": {
            "trustworthy_group": {
                "mean_score": mean_trustworthy,
                "min": min_trustworthy,
                "max": max_trustworthy
            },
            "risky_group": {
                "mean_score": mean_risky,
                "min": min_risky,
                "max": max_risky
            },
            "separation_gap": mean_trustworthy - mean_risky
        },
        "conclusion": "Scores separate perfectly" if min_trustworthy > max_risky else "Overlap exists",
        "details": {
            "trustworthy_scores": trustworthy_scores,
            "risky_scores": risky_scores
        }
    }
    
    os.makedirs('eval_reports', exist_ok=True)
    with open('eval_reports/trust_score_validation_report.json', 'w') as f:
        json.dump(report, f, indent=2)
        
    print(f"Trust Validation Complete.")
    print(f"Trustworthy Mean: {mean_trustworthy:.1f} (Range: {min_trustworthy:.1f}-{max_trustworthy:.1f})")
    print(f"Risky Mean: {mean_risky:.1f} (Range: {min_risky:.1f}-{max_risky:.1f})")
    print(f"Separation Gap: {report['metrics']['separation_gap']:.1f}")

if __name__ == "__main__":
    run_eval()
