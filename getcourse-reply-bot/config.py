import os

from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"{name} is not set")
    return value


OPENAI_API_KEY = _required("OPENAI_API_KEY")
SUPABASE_URL = _required("SUPABASE_URL")
SUPABASE_ANON_KEY = _required("SUPABASE_ANON_KEY")
SUPABASE_SERVICE_KEY = _required("SUPABASE_SERVICE_KEY")
ENCRYPTION_KEY = _required("ENCRYPTION_KEY")
if len(ENCRYPTION_KEY.encode()) not in (16, 24, 32):
    raise ValueError("ENCRYPTION_KEY must be 16, 24 or 32 bytes")

OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
WAIT_TIMEOUT = 15
