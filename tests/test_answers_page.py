from answers_page import parse_threads

PAGE = """
<div class="answers-list">
  <div class="answer_wrapper status-new" data-id="t1" data-lesson-id="7">
    <div class="answer-text">First line<br>Second line</div>
    <div class="file answer-file-box"><div class="simple-filelist-filename">
      <a href="/files/work.pdf?h=1">work.pdf</a></div></div>
    <div class="answer-controls"><button data-action="set_reviewed_at"></button></div>
    <div class="comments"><div class="comment-list">
      <div class="comment lesson-answer-comment teacher-comment" data-id="c1">
        <div class="comment-text">Please add a table</div></div>
      <div class="comment lesson-answer-comment" data-id="c2">
        <div class="comment-text">Done</div>
        <div class="file comment-file-box"><div class="simple-filelist-filename">
          <a href="https://cdn.example.com/v2.docx">v2.docx</a></div></div></div>
    </div></div>
  </div>
</div>
"""


def test_thread_is_parsed_with_its_comments():
    [thread] = parse_threads(PAGE, "https://school.getcourse.ru/")
    assert (thread.thread_id, thread.lesson.id, thread.status_code) == ("t1", "7", "new")
    assert thread.has_new_comments
    assert [m.text for m in thread.messages] == [
        "First line\nSecond line",
        "Please add a table",
        "Done",
    ]
    assert [m.is_teacher_reply for m in thread.messages] == [False, True, False]
    assert thread.last_message_id == "c2"


def test_files_belong_to_the_message_that_has_them():
    [thread] = parse_threads(PAGE, "https://school.getcourse.ru/")
    files = [[(a.type, a.url) for a in m.attachments] for m in thread.messages]
    assert files == [
        [("pdf", "https://school.getcourse.ru/files/work.pdf?h=1")],
        [],
        [("docx", "https://cdn.example.com/v2.docx")],
    ]


def test_comment_keeps_web_links_once_and_only_labels_for_other_schemes():
    pdf = "http://example.com/work.pdf"
    doc = "https://docs.google.com/document/d/abc/edit"
    links = (
        f'Before<a href="{pdf}"><b>My work</b></a>After'
        f'<a href="{doc}">https://docs.google.com/document/d/<b>abc</b>/edit</a>Done '
        '<a href="mailto:user@example.com">Email</a> '
        '<a href="javascript:void(0)">Click</a> '
        '<a href="/work.pdf">Local</a>'
    )
    [thread] = parse_threads(PAGE.replace("Done", links), "https://school.getcourse.ru/")
    assert thread.messages[-1].text.split() == [
        "Before",
        "My",
        "work",
        pdf,
        "After",
        doc,
        "Done",
        "Email",
        "Click",
        "Local",
    ]
