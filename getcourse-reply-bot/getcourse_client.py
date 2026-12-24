"""Drives the GetCourse web page, because the platform has no API for homework answers."""

import asyncio
import hmac
import json
import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from answers_page import Attachment, ExtractedContent, Thread, parse_threads
from config import ENCRYPTION_KEY, WAIT_TIMEOUT
from document_parser import DocumentError, parse_docx
from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    InvalidCookieDomainException,
    NoSuchElementException,
    TimeoutException,
    UnableToSetCookieException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.remote.webdriver import WebDriver
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait
from state_manager import DbStateManager

logger = logging.getLogger(__name__)

SITE_URL = "https://{subdomain}.getcourse.ru/"
COOKIES_DIR = Path(__file__).parent / ".cookies"
DOWNLOAD_TIMEOUT_SECONDS = 60
LOGIN_FORM = "#xdget99945"
SUBDOMAIN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?", re.IGNORECASE)
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/108.0.0.0 Safari/537.36"
)


class LoginRejected(Exception):
    """GetCourse did not accept the email and password."""


class AsyncGetCourseClient:
    """One browser session of one account. Calls must not overlap."""

    def __init__(
        self,
        account_id: str,
        user_id: str,
        subdomain: str,
        email: str,
        password: str,
        state_manager: DbStateManager,
    ):
        # It becomes part of the address and of the cookie file name.
        if not SUBDOMAIN.fullmatch(subdomain):
            raise ValueError(f"Not a GetCourse subdomain: {subdomain!r}")
        self.account_id = account_id
        self.user_id = user_id
        self.subdomain = subdomain
        self._email = email
        self._password = password
        self._state = state_manager
        self.base_url = SITE_URL.format(subdomain=subdomain)
        self._login_url = f"{self.base_url}cms/system/login?required=true"
        self._answers_url = f"{self.base_url}teach/control/answers/unanswered"
        self._cookie_path = COOKIES_DIR / f"cookies_{subdomain}_{account_id}.json"
        # Saved cookies are only for the login they were made with. The key keeps the password
        # from being guessed from the file.
        login = f"{email}\n{password}".encode()
        self._login_mark = hmac.digest(ENCRYPTION_KEY.encode(), login, "sha256").hex()

    async def __aenter__(self) -> "AsyncGetCourseClient":
        self._download_dir = Path(tempfile.mkdtemp(prefix="getcourse-"))
        self._driver = await asyncio.to_thread(_start_driver, self._download_dir)
        self._wait = WebDriverWait(self._driver, WAIT_TIMEOUT)
        try:
            await asyncio.to_thread(self._log_in)
        except BaseException:
            await self._close()
            raise
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._close()

    async def _close(self) -> None:
        await asyncio.to_thread(self._driver.quit)
        shutil.rmtree(self._download_dir, ignore_errors=True)

    async def get_threads_to_process(self) -> list[Thread]:
        threads = await asyncio.to_thread(self._load_threads)
        selected = []
        for thread in threads:
            answered = await self._state.get_last_message_id(self.subdomain, thread.thread_id)
            if answered != thread.last_message_id:
                selected.append(thread)
        logger.info("%s: %d of %d threads to review", self.subdomain, len(selected), len(threads))
        return selected

    async def process_thread_response(self, thread: Thread, text: str) -> None:
        await asyncio.to_thread(self._post_reply, thread.thread_id, text)
        await self._state.update_last_message_id(
            self.subdomain, thread.thread_id, thread.last_message_id
        )
        if thread.has_new_comments:
            await asyncio.to_thread(self._mark, thread.thread_id, "set_reviewed_at")
        if thread.status_code == "new":
            await asyncio.to_thread(self._mark, thread.thread_id, "viewed")
        logger.info("%s: answered thread %s", self.subdomain, thread.thread_id)

    async def session_cookies(self) -> dict[str, str]:
        """Cookies for downloading attachments outside the browser."""
        # get_cookies() returns those of the open page, and a download can leave the course site.
        found = await asyncio.to_thread(
            self._driver.execute_cdp_cmd, "Network.getCookies", {"urls": [self.base_url]}
        )
        return {cookie["name"]: cookie["value"] for cookie in found["cookies"]}

    async def read_docx(self, attachment: Attachment) -> ExtractedContent:
        content = ExtractedContent(
            source_url=attachment.url, filename=attachment.filename, content_type="docx"
        )
        try:
            data = await asyncio.to_thread(self._download, attachment.url)
            content.text_content = await asyncio.to_thread(parse_docx, data)
        except DocumentError as error:
            content.error = str(error)
        return content

    def _log_in(self) -> None:
        if self._restore_session():
            return
        self._driver.get(self._login_url)
        form = self._wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR, LOGIN_FORM)))
        form.find_element(By.NAME, "email").send_keys(self._email)
        form.find_element(By.NAME, "password").send_keys(self._password)
        self._click(form.find_element(By.CSS_SELECTOR, "button.btn-success"))
        try:
            self._wait.until_not(EC.url_contains("/login"))
        except TimeoutException:
            # An error page has the same address, but no form.
            if self._driver.find_elements(By.CSS_SELECTOR, LOGIN_FORM):
                raise LoginRejected(self.subdomain) from None
            raise
        self._save_cookies()

    def _restore_session(self) -> bool:
        if not self._cookie_path.exists():
            return False
        # A cookie can only be set while its own site is open.
        self._driver.get(self.base_url)
        try:
            saved = json.loads(self._cookie_path.read_text(encoding="utf-8"))
            if saved["login"] != self._login_mark:
                raise ValueError("the email or the password was changed")
            for cookie in saved["cookies"]:
                self._driver.add_cookie(cookie)
        except (
            KeyError,
            TypeError,
            ValueError,
            InvalidCookieDomainException,
            UnableToSetCookieException,
        ) as error:
            logger.warning("%s: saved cookies are unusable: %s", self.subdomain, error)
        else:
            self._driver.get(self._answers_url)
            if "/login" not in self._driver.current_url:
                return True
        self._cookie_path.unlink()
        return False

    def _save_cookies(self) -> None:
        COOKIES_DIR.mkdir(exist_ok=True)
        unfinished = self._cookie_path.with_suffix(".tmp")
        saved = {"login": self._login_mark, "cookies": self._driver.get_cookies()}
        unfinished.write_text(json.dumps(saved), encoding="utf-8")
        os.replace(unfinished, self._cookie_path)

    def _load_threads(self) -> list[Thread]:
        self._open_answers()
        return parse_threads(self._driver.page_source, self.base_url)

    def _open_answers(self) -> None:
        self._driver.get(self._answers_url)
        self._wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "div.answers-list")))
        time.sleep(4)  # comments are added by scripts after the list appears

    def _post_reply(self, thread_id: str, text: str) -> None:
        if self._answers_url not in self._driver.current_url:
            self._open_answers()
        thread = self._thread_element(thread_id)
        form = thread.find_element(
            By.CSS_SELECTOR, f"#commentReplyForm-{thread_id}-8, div.gc-comment-form"
        )
        textarea = form.find_element(By.CSS_SELECTOR, "textarea.new-comment-textarea")
        self._click(textarea)
        # A click by script, see _click, does not focus.
        self._driver.execute_script("arguments[0].focus();", textarea)
        # send_keys fails on emoji.
        self._driver.execute_cdp_cmd("Input.insertText", {"text": text})
        if not textarea.get_property("value"):
            raise RuntimeError(f"The reply form of thread {thread_id} takes no text")
        self._click(form.find_element(By.CSS_SELECTOR, "button.btn-send"))
        time.sleep(2)  # the page sends the comment in the background

    def _mark(self, thread_id: str, action: str) -> None:
        selector = f'div.answer-controls button[data-action="{action}"]'
        try:
            self._click(self._thread_element(thread_id).find_element(By.CSS_SELECTOR, selector))
        except (NoSuchElementException, TimeoutException):
            # The answer is already posted and saved, so only the label is out of date.
            logger.warning("%s: thread %s not marked %s", self.subdomain, thread_id, action)

    def _thread_element(self, thread_id: str) -> WebElement:
        selector = f"div.answer_wrapper[data-id='{thread_id}']"
        return self._wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, selector)))

    def _click(self, element: WebElement) -> None:
        self._driver.execute_script("arguments[0].scrollIntoView(true);", element)
        self._wait.until(EC.element_to_be_clickable(element))
        try:
            element.click()
        except ElementClickInterceptedException:
            # The support chat widget can cover the button.
            self._driver.execute_script("arguments[0].click();", element)

    def _download(self, url: str) -> bytes:
        """Download through the browser into an empty folder.

        The file name comes from a student, so it is never used to build a path.
        """
        for leftover in self._download_dir.iterdir():
            leftover.unlink()
        self._driver.get(url)
        deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            files = list(self._download_dir.iterdir())
            if len(files) == 1 and files[0].suffix.lower() == ".docx":
                return files[0].read_bytes()
            time.sleep(0.5)
        raise DocumentError("The DOCX could not be downloaded")


def _start_driver(download_dir: Path) -> WebDriver:
    options = webdriver.ChromeOptions()
    for argument in (
        "--headless=new",
        "--window-size=1920,1080",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        f"--user-agent={USER_AGENT}",
    ):
        options.add_argument(argument)
    options.page_load_strategy = "eager"
    options.add_experimental_option(
        "prefs",
        {
            "download.default_directory": str(download_dir),
            "download.prompt_for_download": False,
            "plugins.always_open_pdf_externally": True,
        },
    )
    return webdriver.Chrome(options=options)
