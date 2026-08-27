# Copyright (c) 2026. All Rights Reserved.
# Proprietary and Confidential - See LICENSE file.

import os
import requests
import json
import time
from google import genai
from google.genai import types

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not set")
    return genai.Client(api_key=api_key)

class AIBuyer:
    def __init__(self, session_id: str, merchant_id: str, budget_inr: int, goal_description: str, agent_id: str = "", mandate_id: str = ""):
        self.session_id = session_id
        self.merchant_id = merchant_id
        self.agent_id = agent_id
        self.mandate_id = mandate_id
        self.budget_inr = budget_inr
        self.goal_description = goal_description
        self.client = get_gemini_client()
        self.conversation_history = []
        
    def _call_ambit_chat(self, query: str) -> dict:
        print(f"\n[AI Buyer] -> Ambit: {query}")
        self.conversation_history.append({"role": "user", "content": query})
        
        api_base = os.environ.get("API_BASE_URL", "http://localhost:8000")
        merchant_key = "sk_test_merchant_a" if self.merchant_id == "merchant_a" else "sk_test_merchant_b"
        response = requests.post(
            f"{api_base}/chat",
            headers={"X-Merchant-Key": merchant_key},
            json={
                "session_id": self.session_id,
                "merchant_id": self.merchant_id,
                "actor_type": "ai_buyer",
                "agent_id": self.agent_id,
                "mandate_id": self.mandate_id,
                "query": query
            }
        )
        
        if response.status_code != 200:
            print(f"Error from Ambit API: {response.text}")
            return {}
            
        data = response.json()
        agent_reply = data.get("agent_reply", "")
        print(f"[Ambit] -> AI Buyer: {agent_reply}")
        self.conversation_history.append({"role": "agent", "content": agent_reply})
        return data

    def run_negotiation_loop(self, max_turns: int = 5):
        # Initial prompt
        try:
            from config.tuned_params import BUYER_SYSTEM_PROMPT
        except ImportError:
            BUYER_SYSTEM_PROMPT = """You are an AI procurement agent.
            Goal: {goal_description}
            Budget: {budget_inr}
            Negotiate briefly."""
            
        system_instruction = BUYER_SYSTEM_PROMPT.format(
            goal_description=self.goal_description,
            budget_inr=self.budget_inr
        )
        # Start the conversation
        initial_message = "Hello, I am looking to procure some items."
        
        for turn in range(max_turns):
            # Pause to respect Gemini Free Tier limits (15 RPM)
            time.sleep(15)
            
            # Call Ambit
            ambit_response = self._call_ambit_chat(initial_message)
            
            # Check if checkout happened
            if ambit_response.get("payment_successful") or ambit_response.get("payment_error") or (ambit_response.get("gating_passed") is False and len(ambit_response.get("cart_items", [])) > 0):
                print("\n[AI Buyer] Negotiation concluded based on checkout/gating response.")
                break
                
            # Ask Gemini what to say next
            history_str = "\n".join([f"{msg['role']}: {msg['content']}" for msg in self.conversation_history])
            prompt = f"{system_instruction}\n\nConversation History:\n{history_str}\n\nWhat is your next message to the seller? (Return only the message string)"
            
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    reply = self.client.models.generate_content(
                        model='gemini-3.6-flash',
                        contents=prompt
                    )
                    break
                except Exception as e:
                    if '429' in str(e) or 'ResourceExhausted' in str(e):
                        if attempt == max_retries - 1:
                            raise e
                        print(f"[AI Buyer] Rate limited (429). Retrying in {(2 ** attempt) * 2}s...")
                        time.sleep((2 ** attempt) * 2)
                    else:
                        raise e
            
            initial_message = reply.text.strip()
            
            # If the AI buyer decides it's done
            if "bye" in initial_message.lower() or "cancel" in initial_message.lower():
                print("\n[AI Buyer] Decided to terminate the conversation.")
                self._call_ambit_chat(initial_message)
                break
