import json
import os
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv
load_dotenv()

from agent.agent import process_request

def compute_jaccard_similarity(list1, list2):
    # Convert lists to counts to handle duplicates properly
    c1 = Counter(list1)
    c2 = Counter(list2)
    
    intersection = sum((c1 & c2).values())
    union = sum((c1 | c2).values())
    
    if union == 0:
        return 1.0 if intersection == 0 else 0.0
    return intersection / union

def run_eval():
    with open('eval/ground_truth_cart_queries.json', 'r') as f:
        data = json.load(f)
        
    results = []
    exact_matches = 0
    total_jaccard = 0.0
    
    for i, item in enumerate(data):
        query = item['query']
        merchant_id = item['merchant_id']
        expected = item['expected_cart_skus']
        
        print(f"[{i+1}/{len(data)}] Evaluating query: '{query[:50]}...'")
        
        try:
            # We enforce mode='baseline' to prevent upsell hallucinations changing the exact match rate
            res = process_request(query, merchant_id=merchant_id, history=[], mode='baseline', session_id="eval_session")
            retrieved = []
            for item in res.get('cart_items', []):
                sku = item.get('sku')
                if sku:
                    qty = item.get('quantity', 1)
                    # For safety, cap qty to a reasonable number to avoid memory issues
                    qty = min(qty, 100)
                    retrieved.extend([sku] * qty)
        except Exception as e:
            print(f"Error calling LLM: {e}")
            retrieved = []
            
        # Ensure we sort before exact match since order doesn't matter
        expected_sorted = sorted(expected)
        retrieved_sorted = sorted(retrieved)
        
        is_exact = (expected_sorted == retrieved_sorted)
        jaccard = compute_jaccard_similarity(retrieved, expected)
        
        if is_exact:
            exact_matches += 1
        total_jaccard += jaccard
        
        results.append({
            "query": query,
            "expected": expected,
            "retrieved": retrieved,
            "exact_match": is_exact,
            "jaccard_similarity": jaccard
        })
        
        # Simple backoff to avoid strict rate limits
        time.sleep(2)
        
    n = len(data)
    report = {
        "metrics": {
            "exact_match_rate": exact_matches / n,
            "mean_jaccard_similarity": total_jaccard / n,
            "total_queries": n
        },
        "limitations": "These accuracy metrics represent a directional prototype result using a static set of ground truth queries. They reflect synthetic scenarios and do not guarantee equivalent real-world retrieval capabilities.",
        "details": results
    }
    
    os.makedirs('eval_reports', exist_ok=True)
    with open('eval_reports/agent_accuracy_report.json', 'w') as f:
        json.dump(report, f, indent=2)
        
    print(f"Cart Accuracy Eval Complete. Exact Match Rate: {report['metrics']['exact_match_rate']:.2%}, Mean Jaccard: {report['metrics']['mean_jaccard_similarity']:.2%}")

if __name__ == "__main__":
    run_eval()
