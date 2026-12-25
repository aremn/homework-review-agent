import asyncio
import signal
from unittest.mock import AsyncMock, Mock

import docx
import pytest
from answers_page import Attachment, ExtractedContent, Lesson, Message, Thread, parse_threads
from getcourse_client import AsyncGetCourseClient, LoginRejected
from reviewer import ReviewError
from selenium.common.exceptions import TimeoutException
from test_documents import encrypt
from worker import Worker, course_cookies
from yarl import URL


class Accounts:
    def __init__(self):
        encrypted, iv = encrypt("password")
        row = {"subdomain": "school", "encrypted_password": encrypted, "iv": iv}
        self.rows = [{"id": "a1", **row}]
        self.log = []

    async def fetch_active(self):
        return self.rows

    async def fetch(self, account_id):
        return next((row for row in self.rows if row["id"] == account_id), None)

    async def set_processing(self, account_id, value):
        self.log.append(("processing", value))

    async def mark_verified(self, account_id):
        self.log.append("verified")

    async def deactivate(self, account):
        self.log.append("deactivated")


class Client:
    user_id, account_id = "u1", "a1"
    base_url = "https://school.getcourse.ru/"

    def __init__(self, threads=(), error=None):
        self.threads, self.error, self.posted = threads, error, []

    async def __aenter__(self):
        if self.error:
            raise self.error
        return self

    async def __aexit__(self, *_):
        pass

    async def get_threads_to_process(self):
        return self.threads

    async def session_cookies(self):
        return {}

    async def read_docx(self, attachment):
        return ExtractedContent(
            source_url=attachment.url, content_type="docx", text_content=attachment.filename
        )

    async def process_thread_response(self, thread, text):
        if thread.thread_id == "closed":
            raise TimeoutException("no reply form")
        self.posted.append((thread.thread_id, text))


class Reviewer:
    def __init__(self):
        self.documents = []

    async def review(self, thread, user_id, account_id, documents):
        if thread.thread_id == "bad":
            raise ReviewError("No prompt")
        self.documents.append(documents)
        return "Good work"


def thread(thread_id, *messages):
    return Thread(thread_id=thread_id, lesson=Lesson(id="7"), messages=messages)


async def run(client):
    accounts, reviewer = Accounts(), Reviewer()
    await Worker(accounts, reviewer, lambda account, password: client).run_cycle()
    return accounts.log, reviewer


async def test_pdf_in_its_own_paragraph_reaches_the_reviewer(monkeypatch):
    async def download(url, session):
        return "Homework text"

    monkeypatch.setattr("document_parser.download_pdf", download)
    html = (
        '<div class="answer_wrapper" data-id="t1" data-lesson-id="7">'
        '<div class="answer-text">Revision<p>https://example.com/work.<b>pdf</b></p>'
        "See page 2</div></div>"
    )
    [submission] = parse_threads(html, Client.base_url)
    _, reviewer = await run(Client([submission]))
    [[document]] = reviewer.documents
    assert document.source_url == "https://example.com/work.pdf"
    assert document.text_content == "Homework text"
    assert submission.messages[0].text == "Revision\nhttps://example.com/work.pdf\nSee page 2"


@pytest.mark.parametrize(
    ("pdf_label", "doc_label"),
    [
        ("My work", "Homework"),
        ("https://example.com/...", "https://docs.google.com/document/d/abc…"),
    ],
)
async def test_homework_hyperlinks_reach_reviewer_once(monkeypatch, pdf_label, doc_label):
    download = AsyncMock(return_value="Homework text")
    monkeypatch.setattr("document_parser.download_pdf", download)
    pdf = "https://example.com/long/work.pdf"
    doc = "https://docs.google.com/document/d/abc123/edit"
    html = (
        '<div class="answer_wrapper" data-id="t1" data-lesson-id="7">'
        f'<div class="answer-text"><a href="{pdf}">{pdf_label}</a>'
        f'<a href="{doc}">{doc_label}</a>See page 2</div></div>'
    )
    _, reviewer = await run(Client(parse_threads(html, Client.base_url)))
    [[work, google]] = reviewer.documents
    assert (work.source_url, work.text_content) == (pdf, "Homework text")
    assert (google.source_url, google.content_type) == (doc, "google")
    download.assert_awaited_once()


async def test_error_is_not_posted_and_does_not_stop_other_threads():
    message = Message(id="m1", text="Answer")
    client = Client([thread("bad", message), thread("closed", message), thread("good", message)])
    log, _ = await run(client)
    assert client.posted == [("good", "Good work")]
    assert log == [("processing", True), ("processing", False), "verified"]


async def test_two_teachers_of_a_school_do_not_both_answer():
    class SharedPage(Client):
        async def get_threads_to_process(self):
            await asyncio.sleep(0)
            return [] if self.posted else self.threads

    accounts = Accounts()
    accounts.rows.append({**accounts.rows[0], "id": "a2", "subdomain": "School"})
    client = SharedPage([thread("t1", Message(id="m1", text="Answer"))])

    class SlowReviewer(Reviewer):
        async def review(self, *args):
            await asyncio.sleep(0.01)
            return await super().review(*args)

    await Worker(accounts, SlowReviewer(), lambda account, password: client).run_cycle()
    assert client.posted == [("t1", "Good work")]


async def test_an_account_switched_off_while_it_waited_is_not_used():
    class SwitchedOff(Accounts):
        async def set_processing(self, account_id, value):
            await super().set_processing(account_id, value)
            self.rows = self.rows[:1]

    accounts = SwitchedOff()
    accounts.rows.append({**accounts.rows[0], "id": "a2"})
    await Worker(accounts, Reviewer(), lambda account, password: Client()).run_cycle()
    assert accounts.log == [("processing", True), ("processing", False), "verified"]


async def test_an_account_moved_to_another_school_waits_for_its_turn_there():
    class Moved(Accounts):
        async def fetch(self, account_id):
            return {**await super().fetch(account_id), "subdomain": "other"}

    accounts = Moved()
    await Worker(accounts, Reviewer(), lambda account, password: Client()).run_cycle()
    assert accounts.log == []


async def test_thread_with_a_teacher_reply_is_not_answered_again():
    reply = Message(id="m2", text="Good work", is_teacher_reply=True)
    client = Client([thread("t1", Message(id="m1", text="Answer"), reply)])
    await run(client)
    assert client.posted == []


async def test_sigterm_finishes_the_reply_and_releases_the_account():
    class StoppedReviewer(Reviewer):
        async def review(self, *args):
            signal.raise_signal(signal.SIGTERM)
            await asyncio.sleep(0.05)
            return await super().review(*args)

    message = Message(id="m1", text="Answer")
    client, accounts = Client([thread("t1", message), thread("t2", message)]), Accounts()
    before = signal.getsignal(signal.SIGTERM)
    try:
        worker = Worker(accounts, StoppedReviewer(), lambda account, password: client)
        accounts.rows.append({**accounts.rows[0], "id": "a2"})
        await asyncio.wait_for(worker.run_until_sigterm(), 10)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert client.posted == [("t1", "Good work")]
    assert accounts.log == [("processing", True), ("processing", False), "verified"]


@pytest.mark.parametrize(
    ("error", "deactivated"), [(LoginRejected("school"), True), (ConnectionError("down"), False)]
)
async def test_only_rejected_credentials_deactivate_the_account(error, deactivated):
    log, _ = await run(Client(error=error))
    assert ("deactivated" in log) is deactivated
    assert ("processing", False) in log
    assert "verified" not in log


async def test_a_failed_deactivation_does_not_end_the_cycle():
    class Unavailable(Accounts):
        async def deactivate(self, account):
            raise ConnectionError("database down")

    accounts = Unavailable()
    client = Client(error=LoginRejected("school"))
    # Otherwise the other accounts would go on in the background, next to the following cycle.
    await Worker(accounts, Reviewer(), lambda account, password: client).run_cycle()
    assert ("processing", False) in accounts.log


async def test_docx_download_timeout_leaves_homework_for_the_next_cycle(monkeypatch, tmp_path):
    browser = AsyncGetCourseClient("a1", "u1", "school", "teacher@example.com", "password", None)
    browser._download_dir = tmp_path
    browser._driver = Mock()
    work = Attachment(type="docx", url="https://school.getcourse.ru/f", filename="work.docx")
    pending = thread("pending", Message(id="1", attachments=[work]))
    client = Client([pending, thread("other", Message(id="2", text="Answer"))])
    client.read_docx = browser.read_docx

    monkeypatch.setattr("getcourse_client.DOWNLOAD_TIMEOUT_SECONDS", 0)
    _, reviewer = await run(client)
    browser._driver.get.assert_called_once_with(work.url)
    assert reviewer.documents == [[]]
    assert client.posted == [("other", "Good work")]

    document = docx.Document()
    document.add_paragraph("My answer")
    browser._driver.get.side_effect = lambda url: document.save(tmp_path / work.filename)
    monkeypatch.setattr("getcourse_client.DOWNLOAD_TIMEOUT_SECONDS", 1)
    client.threads = [pending]
    _, reviewer = await run(client)
    [[read]] = reviewer.documents
    assert read.text_content == "My answer"
    assert client.posted[-1] == ("pending", "Good work")


async def test_files_come_from_the_latest_submission():
    def submission(name):
        file = Attachment(type="docx", url="https://x/f", filename=name)
        return Message(id=name, attachments=[file])

    _, reviewer = await run(
        Client([thread("t1", submission("v1.docx"), submission("v2.docx"), Message(id="m3"))])
    )
    assert [d.text_content for d in reviewer.documents[0]] == ["v2.docx"]


@pytest.mark.parametrize("kind", ["pdf", "docx"])
@pytest.mark.parametrize(("extra", "name"), [("image", "screen.png"), ("unknown", "data.zip")])
async def test_follow_up_keeps_student_document(monkeypatch, kind, extra, name):
    monkeypatch.setattr("document_parser.download_pdf", AsyncMock(return_value="Homework"))
    work = Attachment(type=kind, url="https://x/work", filename=f"work.{kind}")
    example = Attachment(type="pdf", url="https://x/example", filename="example.pdf")
    other = Attachment(type=extra, url="https://x/extra", filename=name)
    messages = [
        Message(id="1", attachments=[work]),
        Message(id="2", attachments=[example], is_teacher_reply=True),
        Message(id="3", attachments=[other]),
    ]
    _, reviewer = await run(Client([thread("t1", *messages)]))
    [[document]] = reviewer.documents
    assert document.source_url == work.url
    assert document.content_type == kind


async def test_attachment_replaces_earlier_links(monkeypatch):
    download = AsyncMock(return_value="Old homework")
    monkeypatch.setattr("document_parser.download_pdf", download)
    work = Attachment(type="docx", url="https://x/v2", filename="v2.docx")
    old = Message(id="1", text="https://x/v1.pdf https://docs.google.com/document/d/abc")
    _, reviewer = await run(Client([thread("t1", old, Message(id="2", attachments=[work]))]))
    assert [doc.source_url for doc in reviewer.documents[0]] == [work.url]
    download.assert_not_called()


async def test_link_replaces_earlier_attachment_without_downloading_it(monkeypatch):
    download = AsyncMock(return_value="Homework")
    monkeypatch.setattr("document_parser.download_pdf", download)
    old = Attachment(type="pdf", url="https://x/v1", filename="v1.pdf")
    latest = "https://example.com/v2.pdf"
    client = Client(
        [thread("t1", Message(id="1", attachments=[old]), Message(id="2", text=latest))]
    )
    client.session_cookies = AsyncMock(return_value={})
    _, reviewer = await run(client)
    assert [doc.source_url for doc in reviewer.documents[0]] == [latest]
    client.session_cookies.assert_not_called()
    download.assert_awaited_once()
    assert download.await_args.args[0] == latest


async def test_attachment_and_link_in_one_submission_are_both_reviewed(monkeypatch):
    monkeypatch.setattr("document_parser.download_pdf", AsyncMock(return_value="Appendix"))
    work = Attachment(type="docx", url="https://x/work", filename="work.docx")
    link = "https://example.com/appendix.pdf"
    message = Message(id="1", attachments=[work], text=link)
    _, reviewer = await run(Client([thread("t1", message)]))
    assert [doc.source_url for doc in reviewer.documents[0]] == [work.url, link]


async def test_image_only_thread_does_not_request_cookies():
    image = Attachment(type="image", url="https://x/screen", filename="screen.png")
    client = Client([thread("t1", Message(id="1", attachments=[image]))])
    client.session_cookies = AsyncMock(return_value={})
    _, reviewer = await run(client)
    assert reviewer.documents == [[]]
    client.session_cookies.assert_not_called()


@pytest.mark.parametrize(
    "latest", ["https://example.com/v2.pdf", "https://docs.google.com/document/d/abc"]
)
async def test_follow_up_keeps_only_the_latest_student_links(monkeypatch, latest):
    downloads = []

    async def download(url, session):
        downloads.append(url)
        return "Homework text"

    monkeypatch.setattr("document_parser.download_pdf", download)
    messages = [
        Message(id="1", text="https://example.com/v1.pdf"),
        Message(id="2", text=latest),
        Message(id="3", text="See https://example.com/example.pdf", is_teacher_reply=True),
        Message(id="4", text="I used https://example.com/reference"),
    ]
    _, reviewer = await run(Client([thread("t1", *messages)]))
    assert [doc.source_url for doc in reviewer.documents[0]] == [latest]
    assert downloads == ([latest] if latest.endswith(".pdf") else [])


@pytest.mark.parametrize("quoted", ["„{url}“.", "“{url}”", "‘{url}’", "{url}…"])
async def test_typographic_punctuation_does_not_hide_a_revision(monkeypatch, quoted):
    download = AsyncMock(return_value="Revised homework")
    monkeypatch.setattr("document_parser.download_pdf", download)
    latest = "https://example.com/v2.pdf"
    messages = [
        Message(id="1", text="https://example.com/v1.pdf"),
        Message(id="2", text=quoted.format(url=latest)),
    ]
    _, reviewer = await run(Client([thread("t1", *messages)]))
    [[document]] = reviewer.documents
    assert document.source_url == latest
    download.assert_awaited_once()
    assert download.await_args.args[0] == latest


async def test_course_login_is_sent_to_the_course_site_only():
    jar = course_cookies("https://school.getcourse.ru/", {"session": "secret"})
    assert "session" in jar.filter_cookies(URL("https://school.getcourse.ru/file/1"))
    for other in ("https://cdn.example.com/1", "https://other.getcourse.ru/1"):
        assert not jar.filter_cookies(URL(other))
