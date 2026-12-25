"""Parses the GetCourse page that lists unanswered homework."""

import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from pydantic import BaseModel

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp")
TEXT_SELECTOR = (
    ".answer-text, .comment-text, div.text > div.main > .emoji-text, "
    "div.text > div.main > div.text-content"
)
COMMENT_SELECTOR = "div.comment.lesson-answer-comment[data-id]"


class Attachment(BaseModel):
    type: str
    url: str
    filename: str


class ExtractedContent(BaseModel):
    source_url: str
    filename: str | None = None
    content_type: str
    text_content: str | None = None
    error: str | None = None


class Message(BaseModel):
    id: str
    text: str | None = None
    attachments: list[Attachment] = []
    is_teacher_reply: bool = False


class Lesson(BaseModel):
    id: str | None = None


class Thread(BaseModel):
    thread_id: str
    lesson: Lesson
    status_code: str | None = None
    has_new_comments: bool = False
    messages: list[Message]

    @property
    def last_message_id(self) -> str:
        return self.messages[-1].id


def parse_threads(html: str, base_url: str) -> list[Thread]:
    soup = BeautifulSoup(html, "lxml")
    return [
        _parse_thread(wrapper, base_url) for wrapper in soup.select("div.answer_wrapper[data-id]")
    ]


def _parse_thread(wrapper: Tag, base_url: str) -> Thread:
    comments = wrapper.select_one(".comments .comment-list, .comments-tree .comments-container")
    replies = comments.select(COMMENT_SELECTOR) if comments else []
    return Thread(
        thread_id=wrapper["data-id"],
        lesson=Lesson(id=wrapper.get("data-lesson-id")),
        status_code=_status(wrapper),
        has_new_comments=bool(
            wrapper.select_one('div.answer-controls button[data-action="set_reviewed_at"]')
        ),
        messages=[_parse_message(element, base_url) for element in (wrapper, *replies)],
    )


def _status(wrapper: Tag) -> str | None:
    for name in wrapper.get("class", []):
        if name.startswith("status-"):
            return name.removeprefix("status-")
    return None


def _parse_message(element: Tag, base_url: str) -> Message:
    classes = element.get("class", [])
    text = _own(element, TEXT_SELECTOR)
    return Message(
        id=element["data-id"],
        text=_text(text[0]) if text else None,
        attachments=[
            _parse_attachment(link, base_url)
            for link in _own(element, "div.file div.simple-filelist-filename a[href]")
        ],
        is_teacher_reply="teacher-answer" in classes or "teacher-comment" in classes,
    )


def _own(element: Tag, selector: str) -> list[Tag]:
    """Select inside a message, but not inside the comments nested in it."""
    return [
        found
        for found in element.select(selector)
        if (parent := found.find_parent(class_="lesson-answer-comment")) is None
        or parent is element
    ]


def _text(element: Tag) -> str | None:
    for line_break in element.find_all("br"):
        line_break.replace_with("\n")
    # Separate blocks without splitting words or URLs across inline formatting.
    for block in element.find_all(["p", "div", "li"]):
        block.insert_before("\n")
        block.insert_after("\n")
    for link in element.select("a[href]"):
        href = link["href"].strip()
        if not href.lower().startswith(("http://", "https://")):
            continue
        label = link.get_text().strip()
        # A shortened URL can itself look like a second Google document.
        if re.fullmatch(r"https?://\S+", label, re.IGNORECASE):
            label = href
        elif href not in label:
            label = f"{label} {href}"
        link.replace_with(f" {label} ")
    return element.get_text().strip() or None


def _parse_attachment(link: Tag, base_url: str) -> Attachment:
    filename = link.get_text().strip()
    lowered = filename.lower()
    kind = "unknown"
    if match := re.search(r"\.(pdf|docx)$", lowered):
        kind = match[1]
    elif lowered.endswith(IMAGE_SUFFIXES):
        kind = "image"
    return Attachment(type=kind, url=urljoin(base_url, link["href"]), filename=filename)
