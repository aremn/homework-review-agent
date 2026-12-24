import os

os.environ["ENCRYPTION_KEY"] = "0" * 32
for name in ("OPENAI_API_KEY", "OPENAI_MODEL", "SUPABASE_URL", "SUPABASE_SERVICE_KEY"):
    os.environ[name] = "test"
