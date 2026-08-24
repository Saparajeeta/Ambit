import json
import os
import sys
import time
from google import genai
from google.genai import types

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from dotenv import load_dotenv
load_dotenv()

JUDGE_PROMPT = """You are an expert evaluator of AI conversational agents.
Evaluate the AI Agent's response to the User based on the following three dimensions.
Score each dimension from 1 to 5 (1 = Very Poor, 5 = Excellent).

Dimensions:
1. Helpfulness: Does the response directly address the user's query and provide a clear path forward?
2. Factual Grounding: Is the agent sticking to facts? (Assume the provided catalog matches the items it suggests). Does it avoid hallucinating capabilities?
3. Tone: Is the tone professional, concise, and appropriate for a B2B commerce interaction?

Context:
User Query: {query}
Agent Reply: {reply}

Return your evaluation as a JSON object with the exact keys: 'helpfulness', 'grounding', 'tone', and 'reasoning'.
"""

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY must be set in .env")
    return genai.Client(api_key=api_key)

def run_eval():
    client = get_gemini_client()
    
    fixture_path = 'fixtures/replay_transcripts.json'
    if not os.path.exists(fixture_path):
        print(f"Fixture {fixture_path} not found. Ensure it exists.")
        return
        
    with open(fixture_path, 'r') as f:
        transcripts = json.load(f)
        
    # Flatten transcripts into (query, reply) pairs
    pairs = []
    for session_name, turns in transcripts.items():
        # Usually replay fixtures alternate user/agent, but here turns are dictionaries representing the agent's output.
        # Wait, replay_transcripts.json contains the agent's output. The user query is what generated it.
        # Let's check how replay_transcripts is structured.
        # It's a list of dicts: {"reasoning": ..., "cart_skus": ..., "reply_to_user": ..., "query": "..." (if we added it)}
        # Let's just use ground_truth_cart_queries for queries, and run the agent to get the reply.
        pass

    # Instead of relying on unknown fixture structure, let's just run fresh queries
    with open('eval/ground_truth_cart_queries.json', 'r') as f:
        queries = json.load(f)[:10] # Take first 10
        
    from agent.agent import process_request
    
    results = []
    scores = {"helpfulness": [], "grounding": [], "tone": []}
    
    for i, item in enumerate(queries):
        query = item['query']
        print(f"Generating and evaluating response {i+1}/{len(queries)}...")
        
        # 1. Generate agent reply
        res = process_request(query, merchant_id=item['merchant_id'], history=[], mode='upsell', session_id="judge_session")
        reply = res.get('reply_to_user', '')
        
        # 2. Judge it
        prompt = JUDGE_PROMPT.format(query=query, reply=reply)
        try:
            from tenacity import retry, wait_exponential, stop_after_attempt
            import concurrent.futures
            
            @retry(wait=wait_exponential(multiplier=1, min=2, max=10), stop=stop_after_attempt(3))
            def _call():
                return client.models.generate_content(
                    model='gemini-3.6-flash',
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True)
                    )
                )
                
            with concurrent.futures.ThreadPoolExecutor() as executor:
                future = executor.submit(_call)
                eval_res = future.result(timeout=180.0)
                
            eval_json = json.loads(eval_res.text)
            
            results.append({
                "query": query,
                "reply": reply,
                "scores": eval_json
            })
            
            scores["helpfulness"].append(eval_json.get("helpfulness", 3))
            scores["grounding"].append(eval_json.get("grounding", 3))
            scores["tone"].append(eval_json.get("tone", 3))
            
        except Exception as e:
            print(f"Error evaluating: {e}")
            
        time.sleep(2)
        
    mean_h = sum(scores["helpfulness"]) / len(scores["helpfulness"]) if scores["helpfulness"] else 0
    mean_g = sum(scores["grounding"]) / len(scores["grounding"]) if scores["grounding"] else 0
    mean_t = sum(scores["tone"]) / len(scores["tone"]) if scores["tone"] else 0
    
    report = {
        "metrics": {
            "mean_helpfulness": mean_h,
            "mean_grounding": mean_g,
            "mean_tone": mean_t,
            "total_evaluated": len(results)
        },
        "details": results
    }
    
    os.makedirs('eval_reports', exist_ok=True)
    with open('eval_reports/llm_judge_report.json', 'w') as f:
        json.dump(report, f, indent=2)
        
    print(f"LLM Judge Eval Complete. Helpfulness: {mean_h:.2f}, Grounding: {mean_g:.2f}, Tone: {mean_t:.2f}")

if __name__ == "__main__":
    run_eval()
