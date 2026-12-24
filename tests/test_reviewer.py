from types import SimpleNamespace

import pytest
from answers_page import ExtractedContent, Lesson, Message, Thread
from reviewer import CLOSING_MESSAGE, LessonPrompt, Reviewer, ReviewError, render_prompt

THREAD = Thread(
    thread_id="t1", lesson=Lesson(id="7"), messages=[Message(id="m1", text="My {{secret}} answer")]
)
DOCUMENT = ExtractedContent(
    source_url="https://x/a.pdf", filename="a.pdf", content_type="pdf", text_content="File text"
)


class Prompts:
    def __init__(self, prompt):
        self.prompt = prompt

    async def for_lesson(self, user_id, lesson_id):
        return self.prompt

    async def by_id(self, user_id, prompt_id):
        return LessonPrompt(f"Closing prompt {prompt_id}")

    async def variables(self, user_id, account_id):
        return {"secret": "do not reveal"}


class OpenAI:
    def __init__(self, content="Good work", finish_reason="stop"):
        self.prompts = []
        message = SimpleNamespace(content=content)
        choice = SimpleNamespace(message=message, finish_reason=finish_reason)
        self.response = SimpleNamespace(choices=[choice])
        self.chat = SimpleNamespace(completions=self)

    async def create(self, messages, **_):
        self.prompts.append(messages[0]["content"])
        return self.response


async def review(prompt, openai):
    return await Reviewer(Prompts(prompt), openai, "m").review(THREAD, "u", "a", [DOCUMENT])


@pytest.mark.parametrize("template", ["Check it.", "Check.\n{history}", "{{document_context}}"])
def test_documents_and_history_are_always_in_the_prompt(template):
    prompt = render_prompt(template, {}, THREAD, [DOCUMENT])
    assert prompt.count("File text") == 1
    assert prompt.count("Студент: My") == 1


def test_braces_in_student_text_are_not_expanded():
    prompt = render_prompt("Rule: {{ secret }}", {"secret": "do not reveal"}, THREAD, [])
    assert prompt.count("do not reveal") == 1
    assert "My {{secret}} answer" in prompt


def test_undefined_variable_is_an_error():
    with pytest.raises(ReviewError, match="course"):
        render_prompt("About {{course}}", {}, THREAD, [])


async def test_model_answer_is_returned():
    assert await review(LessonPrompt("Check it."), OpenAI()) == "Good work"


@pytest.mark.parametrize("reply", [("", "stop"), ("Cut o", "length")])
async def test_incomplete_answer_is_never_returned(reply):
    with pytest.raises(ReviewError):
        await review(LessonPrompt("Check it."), OpenAI(*reply))


async def test_last_turn_uses_the_closing_settings():
    openai = OpenAI()
    fixed = LessonPrompt("p", max_messages_in_thread=1, final_message_text="Bye")
    assert await review(fixed, openai) == "Bye"
    assert await review(LessonPrompt("p", max_messages_in_thread=1), openai) == CLOSING_MESSAGE
    assert openai.prompts == []

    generated = LessonPrompt("p", max_messages_in_thread=1, use_final_message_prompt_id="9")
    assert await review(generated, openai) == "Good work"
    assert "Closing prompt 9" in openai.prompts[0]
