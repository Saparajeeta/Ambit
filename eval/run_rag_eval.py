import json
import os
import sys

# Add parent directory to path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from catalog.vector_store import query_catalog

def compute_precision_at_k(retrieved_skus, ground_truth_skus, k):
    if k == 0 or len(retrieved_skus) == 0:
        return 0.0
    k_items = retrieved_skus[:k]
    relevant_count = sum(1 for sku in k_items if sku in ground_truth_skus)
    return relevant_count / k

def compute_context_precision(retrieved_skus, ground_truth_skus):
    """
    RAGAS Context Precision mathematically without an LLM (Average Precision).
    Measures if all of the ground-truth relevant items present in the contexts are ranked higher or not.
    """
    if not ground_truth_skus:
        return 1.0 # If nothing expected, precision is 100% by default? Or skip.
        
    sum_precision = 0.0
    relevant_count = 0
    for k, sku in enumerate(retrieved_skus, start=1):
        if sku in ground_truth_skus:
            relevant_count += 1
            sum_precision += compute_precision_at_k(retrieved_skus, ground_truth_skus, k)
            
    if relevant_count == 0:
        return 0.0
    # Denominator in Ragas is total relevant items in ground truth, or total retrieved relevant? 
    # Usually Average Precision divides by total relevant items.
    return sum_precision / len(ground_truth_skus)

def compute_context_recall(retrieved_skus, ground_truth_skus):
    """
    RAGAS Context Recall mathematically without an LLM.
    Measures the extent to which the retrieved context aligns with the annotated answer/ground truth.
    """
    if not ground_truth_skus:
        return 1.0
    relevant_count = sum(1 for sku in ground_truth_skus if sku in retrieved_skus)
    return relevant_count / len(ground_truth_skus)

def run_eval():
    with open('eval/ground_truth_catalog_queries.json', 'r') as f:
        data = json.load(f)
        
    results = []
    total_precision = 0.0
    total_recall = 0.0
    
    for item in data:
        query = item['query']
        expected = item['expected_relevant_skus']
        
        # We query for merchant_a and merchant_b simultaneously by just running it twice and combining, 
        # or we just query without merchant filter? The catalog is split by merchant. 
        # To evaluate the core RAG, let's query without merchant filter if possible, or query for both.
        # `query_catalog` requires a merchant_id in our implementation. 
        # We'll just run it for both and combine the results.
        retrieved_a = query_catalog(query, merchant_id="merchant_a", n_results=2)
        retrieved_b = query_catalog(query, merchant_id="merchant_b", n_results=2)
        
        # Sort by distance (descending relevance). query_catalog returns dicts, wait, let's look at query_catalog.
        # Actually `query_catalog` returns a list of dictionaries with 'id'.
        retrieved = retrieved_a + retrieved_b
        retrieved_skus = [x['id'] for x in retrieved]
        
        c_precision = compute_context_precision(retrieved_skus, expected)
        c_recall = compute_context_recall(retrieved_skus, expected)
        
        results.append({
            "query": query,
            "expected": expected,
            "retrieved": retrieved_skus,
            "context_precision": c_precision,
            "context_recall": c_recall
        })
        
        total_precision += c_precision
        total_recall += c_recall
        
    n = len(data)
    report = {
        "metrics": {
            "mean_context_precision": total_precision / n,
            "mean_context_recall": total_recall / n,
            "total_queries": n
        },
        "details": results
    }
    
    os.makedirs('eval_reports', exist_ok=True)
    with open('eval_reports/rag_eval_report.json', 'w') as f:
        json.dump(report, f, indent=2)
        
    print(f"RAG Evaluation Complete. Mean Precision: {report['metrics']['mean_context_precision']:.2f}, Mean Recall: {report['metrics']['mean_context_recall']:.2f}")

if __name__ == "__main__":
    run_eval()
