"""Builds the review for one homework thread."""

import asyncio
import re
from dataclasses import dataclass
from typing import Any

from answers_page import ExtractedContent, Thread
from openai import AsyncOpenAI
from supabase import Client

MAX_DOCUMENT_CHARS = 30_000
MAX_ANSWER_TOKENS = 4_000  # reasoning models also think within this limit
DEFAULT_LESSON = "default"
CLOSING_MESSAGE = (
    "Обсуждение этого вопроса завершено. Если у вас есть другие вопросы, вы можете задать их снова."
)


class ReviewError(Exception):
    """There is no answer that may be shown to a student."""


@dataclass(frozen=True)
class LessonPrompt:
    prompt_text: str
    max_messages_in_thread: int | None = None
    final_message_text: str | None = None
    use_final_message_prompt_id: str | None = None

    def is_last_turn(self, thread: Thread) -> bool:
        limit = self.max_messages_in_thread
        return bool(limit) and len(thread.messages) >= limit


class PromptStore:
    def __init__(self, client: Client):
        self._client = client

    async def for_lesson(self, user_id: str, lesson_id: str) -> LessonPrompt:
        """Return the lesson's prompt, or the teacher's default prompt if it has none."""
        rows = await self._rows(
            self._prompts(user_id).in_("lesson_id", [lesson_id, DEFAULT_LESSON])
        )
        by_lesson = {row.pop("lesson_id"): row for row in rows}
        row = by_lesson.get(lesson_id) or by_lesson.get(DEFAULT_LESSON)
        if row is None:
            raise ReviewError(f"No prompt for lesson {lesson_id}")
        return LessonPrompt(**row)

    async def by_id(self, user_id: str, prompt_id: str) -> LessonPrompt:
        rows = await self._rows(self._prompts(user_id).eq("id", prompt_id))
        if not rows:
            raise ReviewError(f"No prompt {prompt_id}")
        del rows[0]["lesson_id"]
        return LessonPrompt(**rows[0])

    async def variables(self, user_id: str, account_id: str) -> dict[str, str]:
        rows = await self._rows(
            self._client.table("course_variables")
            .select("variable_name, variable_value")
            .eq("user_id", user_id)
            .eq("getcourse_account_id", account_id)
        )
        return {row["variable_name"]: row["variable_value"] for row in rows}

    def _prompts(self, user_id: str):
        fields = "lesson_id, " + ", ".join(LessonPrompt.__dataclass_fields__)
        return self._client.table("prompts").select(fields).eq("user_id", user_id)

    async def _rows(self, query) -> list[dict[str, Any]]:
        return (await asyncio.to_thread(query.execute)).data


class Reviewer:
    def __init__(self, prompts: PromptStore, openai: AsyncOpenAI, model: str):
        self._prompts = prompts
        self._openai = openai
        self._model = model

    async def review(
        self, thread: Thread, user_id: str, account_id: str, documents: list[ExtractedContent]
    ) -> str:
        prompt = await self._prompts.for_lesson(user_id, thread.lesson.id)
        if prompt.is_last_turn(thread):
            if not prompt.use_final_message_prompt_id:
                return prompt.final_message_text or CLOSING_MESSAGE
            prompt = await self._prompts.by_id(user_id, prompt.use_final_message_prompt_id)
        variables = await self._prompts.variables(user_id, account_id)
        return await self._ask(render_prompt(prompt.prompt_text, variables, thread, documents))

    async def _ask(self, prompt: str) -> str:
        response = await self._openai.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            max_completion_tokens=MAX_ANSWER_TOKENS,
        )
        choice = response.choices[0]
        text = (choice.message.content or "").strip()
        if choice.finish_reason != "stop" or not text:
            raise ReviewError(f"Incomplete model answer: {choice.finish_reason}")
        return text


def render_prompt(
    template: str, variables: dict[str, str], thread: Thread, documents: list[ExtractedContent]
) -> str:
    """Fill {{variables}}, {{document_context}} and {history}.

    Student text is inserted last and in one pass, so braces in it are never expanded.
    """
    history = format_history(thread)
    context = format_documents(documents)
    if "{history}" not in template:
        template += "\n\nИстория переписки:\n{history}\n\nТвой ответ:"
    if documents and not re.search(r"\{\{\s*document_context\s*\}\}", template):
        template = template.replace("{history}", "{{document_context}}\n\n{history}", 1)

    def fill(match: re.Match) -> str:
        name = match["name"]
        if name is None:
            return history
        if name == "document_context":
            return context
        if name not in variables:
            raise ReviewError(f"Undefined variable in the prompt: {name}")
        return variables[name]

    return re.sub(r"\{\{\s*(?P<name>\w+)\s*\}\}|\{history\}", fill, template)


def format_history(thread: Thread) -> str:
    lines = []
    for message in thread.messages:
        role = "Преподаватель" if message.is_teacher_reply else "Студент"
        lines.append(f"{role}: {message.text or '[Нет текста]'}")
    return "\n".join(lines)


def format_documents(documents: list[ExtractedContent]) -> str:
    parts = []
    for document in documents:
        if document.error:
            body = f"[Документ не прочитан: {document.error}]"
        else:
            body = document.text_content[:MAX_DOCUMENT_CHARS]
            if len(document.text_content) > MAX_DOCUMENT_CHARS:
                body += "\n[текст документа сокращён]"
        parts.append(f"--- Документ: {document.filename or document.source_url} ---\n{body}")
    return "\n\n".join(parts)
