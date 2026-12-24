"""Runs the client in a real headless Chrome against a small imitation of GetCourse."""

import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import docx
import getcourse_client
import pytest
from getcourse_client import AsyncGetCourseClient, LoginRejected
from selenium.common.exceptions import TimeoutException

LOGIN = """<form id="xdget99945" method="post" action="/cms/system/login">
<input name="email"><input name="password" type="password">
<button class="btn-success">Log in</button></form>"""

ANSWERS = """<div class="answers-list">
<div class="answer_wrapper status-new" data-id="t1" data-lesson-id="7">
  <div class="answer-text">My answer</div>
  <div class="file answer-file-box"><div class="simple-filelist-filename">
    <a href="/files/1">../../work.docx</a></div></div>
  <div class="answer-controls"><button data-action="viewed" onclick="send('viewed')">Seen</button>
  </div>
  <div class="gc-comment-form"><textarea class="new-comment-textarea"></textarea>
    <button class="btn-send" onclick="send(this.previousElementSibling.value)">Send</button></div>
</div></div>
<script>const send = text => fetch('/sent', {method: 'POST', body: text})</script>"""


def docx_file():
    document, file = docx.Document(), io.BytesIO()
    document.add_paragraph("Text from the file")
    document.save(file)
    return file.getvalue()


class Site(BaseHTTPRequestHandler):
    sent: list[str]
    logins: list[str]

    def do_GET(self):
        if self.path == "/files/1":
            self.reply(docx_file(), {"Content-Disposition": 'attachment; filename="work.docx"'})
        elif "session=ok" in self.headers.get("Cookie", "") or self.path.startswith("/cms"):
            self.reply((LOGIN if self.path.startswith("/cms") else ANSWERS).encode())
        else:
            self.redirect("/cms/system/login")

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/sent":
            self.sent.append(body)
            self.reply(b"")
            return
        password = parse_qs(body)["password"][0]
        self.logins.append(password)
        if password == "right":
            self.redirect("/teach/control/answers/unanswered", {"Set-Cookie": "session=ok; Path=/"})
        elif password == "overloaded":
            self.reply(b"502 Bad Gateway")
        else:
            self.redirect("/cms/system/login")

    def reply(self, body, headers=None):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def redirect(self, location, headers=None):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()

    def log_message(self, *_):
        pass


class State:
    def __init__(self):
        self.saved = {}

    async def get_last_message_id(self, subdomain, thread_id):
        return self.saved.get(thread_id)

    async def update_last_message_id(self, subdomain, thread_id, message_id):
        self.saved[thread_id] = message_id


@pytest.fixture
def site(monkeypatch, tmp_path):
    Site.sent, Site.logins = [], []
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(getcourse_client, "SITE_URL", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setattr(getcourse_client, "COOKIES_DIR", tmp_path)
    monkeypatch.setattr(getcourse_client, "WAIT_TIMEOUT", 3)
    yield Site
    server.shutdown()
    server.server_close()


def client(password, state=None, email="me@example.com"):
    return AsyncGetCourseClient("a1", "u1", "school", email, password, state or State())


async def test_thread_is_read_answered_and_marked(site):
    state = State()
    async with client("right", state) as browser:
        [thread] = await browser.get_threads_to_process()
        document = await browser.read_docx(thread.messages[0].attachments[0])
        assert (document.text_content, document.error) == ("Text from the file", None)
        await browser.process_thread_response(thread, "Хорошо 👍\nВторая строка")
    assert site.sent == ["Хорошо 👍\nВторая строка", "viewed"]
    assert state.saved == {"t1": "t1"}

    async with client("right", state) as browser:
        # The page still marks the thread as new.
        assert await browser.get_threads_to_process() == []
    assert site.logins == ["right"], "the second session must reuse the saved cookies"


async def test_a_reply_is_typed_into_a_covered_form(site):
    async with client("right") as browser:
        [thread] = await browser.get_threads_to_process()
        browser._driver.execute_script(
            "document.body.insertAdjacentHTML('beforeend',"
            " '<div style=\"position:fixed;inset:0;z-index:9\">Support</div>')"
        )
        await browser.process_thread_response(thread, "Good")
    assert site.sent[0] == "Good"


async def test_the_login_is_known_after_a_download_from_another_site(site):
    async with client("right") as browser:
        browser._driver.get("data:text/html,404")
        assert await browser.session_cookies() == {"session": "ok"}


async def test_wrong_password_is_reported(site):
    with pytest.raises(LoginRejected):
        async with client("wrong"):
            pass


async def test_saved_cookies_are_not_used_after_a_change_of_the_login(site):
    async with client("right"):
        pass
    async with client("right", email="other@example.com"):
        pass
    assert site.logins == ["right", "right"]
    with pytest.raises(LoginRejected):
        async with client("wrong", email="other@example.com"):
            pass


async def test_error_page_after_login_is_not_a_wrong_password(site):
    with pytest.raises(TimeoutException):
        async with client("overloaded"):
            pass


@pytest.mark.parametrize(
    "content", ['[{"name": "ses', '[{"name": "session", "value": "ok"}]', "{}"]
)
async def test_unusable_cookie_file_leads_to_a_new_login(site, tmp_path, content):
    (tmp_path / "cookies_school_a1.json").write_text(content, encoding="utf-8")
    async with client("right"):
        pass
    assert site.logins == ["right"]


@pytest.mark.parametrize("subdomain", ["localhost:8080#", "x/../../target", "a.b", ""])
def test_only_a_subdomain_is_accepted(subdomain):
    with pytest.raises(ValueError):
        AsyncGetCourseClient("a1", "u1", subdomain, "me@example.com", "right", State())
