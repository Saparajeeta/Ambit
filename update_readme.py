import json
import time
import re

print("Waiting for growth_metrics to finish...")
while True:
    try:
        with open("growth_metrics_output.txt", "r", encoding="utf-8") as f:
            content = f.read()
            if "=== RESULTS ===" in content:
                break
    except Exception:
        pass
    time.sleep(5)

print("Finished! Reading JSON...")
with open("growth_metrics_report.json", "r", encoding="utf-8") as f:
    data = json.load(f)

baseline_avg = data["baseline"]["avg_cart_value"]
baseline_var = data["baseline"]["variance"]
baseline_attach = data["baseline"]["attach_rate_pct"]

upsell_avg = data["upsell"]["avg_cart_value"]
upsell_var = data["upsell"]["variance"]
upsell_attach = data["upsell"]["attach_rate_pct"]

print("Updating README.md...")
with open("README.md", "r", encoding="utf-8") as f:
    readme = f.read()

readme = re.sub(r"- \*\*Baseline Agent:\*\* Avg Cart Value: .*", f"- **Baseline Agent:** Avg Cart Value: INR {baseline_avg:.2f} (Var: {baseline_var:.2e}) | Attach Rate: {baseline_attach:.1f}%", readme)
readme = re.sub(r"- \*\*Upsell Agent:\*\* Avg Cart Value: .*", f"- **Upsell Agent:** Avg Cart Value: INR {upsell_avg:.2f} (Var: {upsell_var:.2e}) | Attach Rate: {upsell_attach:.1f}%", readme)

with open("README.md", "w", encoding="utf-8") as f:
    f.write(readme)

print("Done updating README.md!")
