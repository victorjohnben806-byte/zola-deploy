"""List the models your Groq key can use. Run: GROQ_API_KEY=... python check_models.py"""
import os

import requests

key = os.environ.get("GROQ_API_KEY")
if not key:
    raise SystemExit("Set GROQ_API_KEY first.")

resp = requests.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
resp.raise_for_status()
for m in sorted(resp.json().get("data", []), key=lambda m: m["id"]):
    print(m["id"])
