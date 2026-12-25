import asyncio
import contextlib
import logging
import signal
from collections.abc import Callable
from typing import Any

import aiohttp
import config
from answers_page import ExtractedContent, Message, Thread
from credential_manager import AccountStore, decrypt_password
from document_parser import public_session, read_links, read_pdf_attachment
from getcourse_client import AsyncGetCourseClient, LoginRejected
from openai import AsyncOpenAI
from reviewer import PromptStore, Reviewer, ReviewError
from state_manager import DbStateManager
from supabase import create_client
from yarl import URL

logger = logging.getLogger(__name__)

CHECK_INTERVAL_SECONDS = 30


class Worker:
    def __init__(
        self,
        accounts: AccountStore,
        reviewer: Reviewer,
        create_client: Callable[[dict[str, Any], str], AsyncGetCourseClient],
    ):
        self._accounts = accounts
        self._reviewer = reviewer
        self._create_client = create_client
        self._stopping = asyncio.Event()

    async def run_until_sigterm(self) -> None:
        """On SIGTERM finish the replies in progress and release the accounts."""
        loop = asyncio.get_running_loop()
        signal.signal(signal.SIGTERM, lambda *_: loop.call_soon_threadsafe(self._stopping.set))
        while not self._stopping.is_set():
            try:
                await self.run_cycle()
            except Exception:
                logger.exception("Could not load accounts")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stopping.wait(), CHECK_INTERVAL_SECONDS)

    async def run_cycle(self) -> None:
        accounts = await self._accounts.fetch_active()
        schools: dict[str, list[str]] = {}
        for account in accounts:
            schools.setdefault(account["subdomain"].lower(), []).append(account["id"])
        await asyncio.gather(*(self._process_school(*school) for school in schools.items()))

    async def _process_school(self, school: str, account_ids: list[str]) -> None:
        """Teachers of one school see the same threads. At the same time, both would answer."""
        for account_id in account_ids:
            if self._stopping.is_set():
                return
            await self._process_account(account_id, school)

    async def _process_account(self, account_id: str, school: str) -> None:
        """One failing account must not stop the others."""
        try:
            # The accounts before it may have taken minutes, and the teacher may have changed this one.
            account = await self._accounts.fetch(account_id)
            if account is None or account["subdomain"].lower() != school:
                return  # a teacher who moved to another school waits for its turn in the next cycle
            password = decrypt_password(account["encrypted_password"], account["iv"])
            await self._accounts.set_processing(account_id, True)
            try:
                async with self._create_client(account, password) as client:
                    await self._process_threads(client)
            except LoginRejected:
                logger.warning("Account %s: credentials rejected, deactivating", account_id)
                await self._accounts.deactivate(account)
                return
            finally:
                await self._accounts.set_processing(account_id, False)
            await self._accounts.mark_verified(account_id)
        except Exception:
            # A browser or network failure says nothing about the credentials.
            logger.exception("Account %s: failed, will retry", account_id)

    async def _process_threads(self, client: AsyncGetCourseClient) -> None:
        # One browser per account, so its threads are processed one at a time.
        for thread in await client.get_threads_to_process():
            if self._stopping.is_set():
                return
            if thread.messages[-1].is_teacher_reply:
                continue
            try:
                documents = await self._read_documents(client, thread)
                answer = await self._reviewer.review(
                    thread, client.user_id, client.account_id, documents
                )
                await client.process_thread_response(thread, answer)
            except ReviewError as error:
                logger.warning("Thread %s: not answered. %s", thread.thread_id, error)
            except Exception:
                logger.exception("Thread %s: not answered", thread.thread_id)

    async def _read_documents(
        self, client: AsyncGetCourseClient, thread: Thread
    ) -> list[ExtractedContent]:
        documents = []
        if submission := _last_submission(thread):
            jar = course_cookies(client.base_url, await client.session_cookies())
            async with aiohttp.ClientSession(cookie_jar=jar) as session:
                for attachment in submission.attachments:
                    if attachment.type == "pdf":
                        documents.append(await read_pdf_attachment(attachment, session))
                    elif attachment.type == "docx":
                        documents.append(await client.read_docx(attachment))
        async with public_session() as session:
            for message in reversed(thread.messages):
                if message.is_teacher_reply or not message.text:
                    continue
                if links := await read_links(message.text, session):
                    documents.extend(links)
                    break
        return documents


def course_cookies(base_url: str, cookies: dict[str, str]) -> aiohttp.CookieJar:
    """The teacher's login, sent to the course site only and never after a redirect elsewhere."""
    jar = aiohttp.CookieJar()
    jar.update_cookies(cookies, URL(base_url))
    return jar


def _last_submission(thread: Thread) -> Message | None:
    """The newest student message with a PDF or DOCX attachment."""
    for message in reversed(thread.messages):
        if message.is_teacher_reply:
            continue
        if any(attachment.type in ("pdf", "docx") for attachment in message.attachments):
            return message
    return None


def build_worker() -> Worker:
    # The worker serves every teacher, so access policies for a single user do not fit it.
    supabase = create_client(config.SUPABASE_URL, config.SUPABASE_SERVICE_KEY)
    state = DbStateManager(supabase)
    openai = AsyncOpenAI(api_key=config.OPENAI_API_KEY)

    def client_for(account: dict[str, Any], password: str) -> AsyncGetCourseClient:
        return AsyncGetCourseClient(
            account_id=account["id"],
            user_id=account["user_id"],
            subdomain=account["subdomain"],
            email=account["email"],
            password=password,
            state_manager=state,
        )

    reviewer = Reviewer(PromptStore(supabase), openai, config.OPENAI_MODEL)
    return Worker(AccountStore(supabase), reviewer, client_for)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(build_worker().run_until_sigterm())
