import os
import requests
import json
from google import genai
from google.genai import types

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY not set")
    return genai.Client(api_key=api_key)

class AIBuyer:
    def __init__(self, session_id: str, merchant_id: str, budget_inr: int, goal_description: str):
        self.session_id = session_id
        self.merchant_id = merchant_id
        self.budget_inr = budget_inr
        self.goal_description = goal_description
        self.client = get_gemini_client()
        self.conversation_history = []
        
    def _call_ambit_chat(self, query: str) -> dict:
        print(f"\n[AI Buyer] -> Ambit: {query}")
        self.conversation_history.append({"role": "user", "content": query})
        
        response = requests.post(
            "http://localhost:8000/chat",
            json={
                "session_id": self.session_id,
                "merchant_id": self.merchant_id,
                "actor_type": "ai_buyer",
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
        system_instruction = f"""
        You are an autonomous AI procurement agent.
        Your goal: {self.goal_description}
        Your strict budget: ₹{self.budget_inr}
        
        You are talking to an AI sales agent. You must negotiate, find the right products, and ask them to checkout when you are ready.
        If they say your request exceeds your budget or their limits, you must adjust your request or end the conversation.
        
        Respond with your exact next message to the sales agent. Keep it brief. 
        """
        
        # Start the conversation
        initial_message = "Hello, I am looking to procure some items."
        
        for turn in range(max_turns):
            # Call Ambit
            ambit_response = self._call_ambit_chat(initial_message)
            
            # Check if checkout happened
            if ambit_response.get("payment_successful") or ambit_response.get("payment_error") or (ambit_response.get("gating_passed") is False and len(ambit_response.get("cart_items", [])) > 0):
                print("\n[AI Buyer] Negotiation concluded based on checkout/gating response.")
                break
                
            # Ask Gemini what to say next
            history_str = "\n".join([f"{msg['role']}: {msg['content']}" for msg in self.conversation_history])
            prompt = f"{system_instruction}\n\nConversation History:\n{history_str}\n\nWhat is your next message to the seller? (Return only the message string)"
            
            reply = self.client.models.generate_content(
                model='gemini-2.5-flash',
                contents=prompt
            )
            
            initial_message = reply.text.strip()
            
            # If the AI buyer decides it's done
            if "bye" in initial_message.lower() or "cancel" in initial_message.lower():
                print("\n[AI Buyer] Decided to terminate the conversation.")
                self._call_ambit_chat(initial_message)
                break
