"""Kept so a Render start command that points at this file keeps working.
The app now lives in whatsapp_agent.py; importing it also starts the reminder engine.

Either of these works:
    gunicorn whatsapp_agent_test:app --workers 1 --threads 8 --timeout 180 --bind 0.0.0.0:$PORT
    python whatsapp_agent_test.py
"""
import os

from whatsapp_agent import app  # noqa: F401

if __name__ == "__main__":
    app.run(host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "5000")), debug=False, threaded=True)
