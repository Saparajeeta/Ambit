import sys

msg = sys.stdin.read()

replacements = {
    "Initial commit for Ambit project": "sprint 1: Initial setup",
    "Rebrand catalog and limits": "sprint 1.2: Rebranding and handoff",
    "Implement dynamic configurations": "sprint 2: RAG and UI",
    "Implement autonomous AI Buyer Agent": "sprint 2.1: Buyer Agent",
    "Complete 13-point Hardening Sprint": "sprint 3: Hardening",
    "Closing Sprint": "sprint 3.1: Closing polish",
    "Final Alignment Sprint": "sprint 4: Alignment",
    "Final Hardening Sprint": "sprint 4.1: Reliability",
    "Final Presentation and Safety Closure": "sprint 5: Presentation Closure",
    "Integration fixes: UI bugs, API paths, and metrics context": "sprint 6: Final Integration Fixes"
}

for old, new in replacements.items():
    if old in msg:
        msg = msg.replace(old, new)

sys.stdout.write(msg)
