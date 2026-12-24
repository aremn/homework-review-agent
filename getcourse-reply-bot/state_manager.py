import asyncio
from datetime import UTC, datetime

from supabase import Client


class DbStateManager:
    """Remembers the last student message answered in each thread.

    Errors are not hidden. If the state cannot be read, treating the thread as new would send
    the student a second answer.
    """

    def __init__(self, client: Client):
        self._client = client

    async def get_last_message_id(self, subdomain: str, thread_id: str) -> str | None:
        query = (
            self._client.table("bot_processing_state")
            .select("last_message_id")
            .eq("subdomain", subdomain)
            .eq("thread_id", thread_id)
            .limit(1)
        )
        rows = (await asyncio.to_thread(query.execute)).data
        return rows[0]["last_message_id"] if rows else None

    async def update_last_message_id(self, subdomain: str, thread_id: str, message_id: str) -> None:
        query = self._client.table("bot_processing_state").upsert(
            {
                "subdomain": subdomain,
                "thread_id": thread_id,
                "last_message_id": message_id,
                "updated_at": datetime.now(UTC).isoformat(),
            },
            on_conflict="subdomain, thread_id",
        )
        await asyncio.to_thread(query.execute)
