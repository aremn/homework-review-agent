import asyncio
from datetime import UTC, datetime
from typing import Any

from config import ENCRYPTION_KEY
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from supabase import Client


class AccountStore:
    """GetCourse accounts of every teacher."""

    def __init__(self, client: Client):
        self._client = client

    async def fetch_active(self) -> list[dict[str, Any]]:
        query = self._client.table("getcourse_accounts").select("*").eq("is_active", True)
        return (await asyncio.to_thread(query.execute)).data

    async def fetch(self, account_id: str) -> dict[str, Any] | None:
        """The account as it is now, or None if it is not active any more."""
        query = (
            self._client.table("getcourse_accounts")
            .select("*")
            .eq("id", account_id)
            .eq("is_active", True)
        )
        return next(iter((await asyncio.to_thread(query.execute)).data), None)

    async def set_processing(self, account_id: str, is_processing: bool) -> None:
        await self._update(account_id, {"is_currently_processing": is_processing})

    async def mark_verified(self, account_id: str) -> None:
        await self._update(account_id, _verification("success"))

    async def deactivate(self, account: dict[str, Any]) -> None:
        """Stop using an account whose credentials do not work, so it is not locked out.

        If the teacher has just corrected them, the new ones get their try.
        """
        tried = {key: account[key] for key in ("id", "subdomain", "email", "encrypted_password")}
        query = (
            self._client.table("getcourse_accounts")
            .update({**_verification("failed"), "is_active": False})
            .match(tried)
        )
        await asyncio.to_thread(query.execute)

    async def _update(self, account_id: str, values: dict[str, Any]) -> None:
        query = self._client.table("getcourse_accounts").update(values).eq("id", account_id)
        await asyncio.to_thread(query.execute)


def _verification(status: str) -> dict[str, Any]:
    return {
        "last_verification_status": status,
        "last_verified_at": datetime.now(UTC).isoformat(),
    }


def decrypt_password(encrypted_password_hex: str, iv_hex: str) -> str:
    """Raise ValueError if the password cannot be decrypted with ENCRYPTION_KEY."""
    cipher = Cipher(algorithms.AES(ENCRYPTION_KEY.encode()), modes.CBC(bytes.fromhex(iv_hex)))
    decryptor = cipher.decryptor()
    padded = decryptor.update(bytes.fromhex(encrypted_password_hex)) + decryptor.finalize()
    unpadder = padding.PKCS7(algorithms.AES.block_size).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")
