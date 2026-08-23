import traceback
import sys

# Ensure d:\Ambit is in path
sys.path.insert(0, r"d:\Ambit")

try:
    from agent.agent import process_request
    print(process_request("I need a POS device for my store.", merchant_id="merchant_a", history=[], mode="baseline", session_id="test_sess"))
except Exception as e:
    traceback.print_exc()
