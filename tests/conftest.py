"""
Test bootstrap.

* Every test session runs against a throw-away SQLite file (AMBIT_DB_PATH) so the suite never
  touches - or depends on - a developer's real audit database.
* Secrets are set to test values *before* any Ambit module is imported.
* Legacy tests use unsigned agents, so the default here is AMBIT_AGENT_AUTH=permissive.
  Tests of the secure default (enforce) set it explicitly via monkeypatch.
"""
import os
import sys
import tempfile

_tmp = tempfile.mkdtemp(prefix="ambit_tests_")
os.environ["AMBIT_DB_PATH"] = os.path.join(_tmp, "audit_test.db")
os.environ.setdefault("RAZORPAY_KEY_ID", "rzp_test_dummy")
os.environ.setdefault("RAZORPAY_KEY_SECRET", "dummy_secret")
os.environ.setdefault("GEMINI_API_KEY", "dummy_gemini_key")
os.environ["ADMIN_TOKEN"] = "test_admin"
os.environ["MANDATE_SECRET_KEY"] = "test_mandate_secret"
os.environ["RAZORPAY_WEBHOOK_SECRET"] = "test_webhook"
os.environ["AMBIT_SIMULATE_PAYMENTS"] = "true"
os.environ["AMBIT_AGENT_AUTH"] = "permissive"
os.environ["AMBIT_ADMIN_RPM"] = "100000"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
