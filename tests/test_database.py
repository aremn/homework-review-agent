"""The real Supabase and OpenAI clients. Only their HTTP requests are answered here."""

import json

import httpx
import openai
import pytest
import worker
from answers_page import Lesson, Message, Thread
from reviewer import ReviewError
from supabase import create_client
from supabase.lib.client_options import SyncClientOptions

ACCOUNT = {
    "encrypted_password": "00",
    "id": "a1",
    "user_id": "u1",
    "subdomain": "school",
    "email": "t@x.y",
    "is_active": True,
}


class Database:
    """The part of PostgREST that the worker uses."""

    def __init__(self, **tables):
        self.tables = tables

    def __call__(self, request):
        rows = self.tables[request.url.path.rsplit("/", 1)[1]]
        params = dict(request.url.params)
        if request.method == "POST":
            new = json.loads(request.content)
            key = params["on_conflict"].split(",")
            rows[:] = [row for row in rows if any(row[name] != new[name] for name in key)] + [new]
            return httpx.Response(201, json=[new])
        fields, limit = params.pop("select", "*"), int(params.pop("limit", 100))
        found = [row for row in rows if all(matches(row, *item) for item in params.items())]
        if request.method == "PATCH":
            for row in found:
                row.update(json.loads(request.content))
        if fields != "*":
            names = fields.replace(" ", "").split(",")
            found = [{name: row[name] for name in names} for row in found]
        return httpx.Response(200, json=found[:limit])


def matches(row, column, condition):
    operator, _, value = condition.partition(".")
    allowed = {"eq": [value], "in": value.strip("()").split(",")}[operator]
    return str(row[column]).lower() in [item.strip('"').lower() for item in allowed]


def prompt(user_id, lesson_id, text, **values):
    empty = {
        "id": text,
        "max_messages_in_thread": None,
        "final_message_text": None,
        "use_final_message_prompt_id": None,
    }
    return {**empty, "user_id": user_id, "lesson_id": lesson_id, "prompt_text": text, **values}


def variable(user_id, account_id, value):
    return {
        "user_id": user_id,
        "getcourse_account_id": account_id,
        "variable_name": "course",
        "variable_value": value,
    }


@pytest.fixture
def database():
    return Database(
        getcourse_accounts=[ACCOUNT.copy(), {**ACCOUNT, "id": "a2"}],
        bot_processing_state=[],
        prompts=[
            prompt("u2", "7", "Other teacher"),
            prompt("u1", "default", "Default {{course}}"),
            prompt("u1", "7", "Lesson {{course}}"),
        ],
        course_variables=[
            variable("u1", "a1", "Biology"),
            variable("u1", "a2", "Physics"),
            variable("u2", "a1", "Law"),
        ],
    )


@pytest.fixture
def questions():
    return []


@pytest.fixture
def built(database, questions, monkeypatch):
    def model(request):
        questions.append(json.loads(request.content))
        message = {"role": "assistant", "content": "Good work"}
        choice = {"index": 0, "message": message, "finish_reason": "stop"}
        answer = {"id": "1", "object": "chat.completion", "created": 1, "model": "m"}
        return httpx.Response(200, json={**answer, "choices": [choice]})

    def supabase(_, key):
        client = httpx.Client(transport=httpx.MockTransport(database))
        return create_client("http://db.test", key, SyncClientOptions(httpx_client=client))

    def model_client(api_key):
        client = httpx.AsyncClient(transport=httpx.MockTransport(model))
        return openai.AsyncOpenAI(api_key=api_key, http_client=client)

    monkeypatch.setattr(worker, "create_client", supabase)
    monkeypatch.setattr(worker, "AsyncOpenAI", model_client)
    return worker.build_worker()


def thread(lesson_id):
    message = Message(id="m1", text="Answer")
    return Thread(thread_id="t1", lesson=Lesson(id=lesson_id), messages=[message])


@pytest.mark.parametrize(
    ("lesson_id", "expected"), [("7", "Lesson Biology"), ("8", "Default Biology")]
)
async def test_a_lesson_uses_the_prompt_of_its_teacher(built, questions, lesson_id, expected):
    assert await built._reviewer.review(thread(lesson_id), "u1", "a1", []) == "Good work"
    assert questions[0]["model"] == "test"
    assert questions[0]["messages"][0]["content"].startswith(expected)
    assert questions[0]["max_completion_tokens"] > 0


async def test_the_last_answer_can_have_its_own_prompt(built, database, questions):
    database.tables["prompts"][2].update(
        max_messages_in_thread=1, use_final_message_prompt_id="end"
    )
    with pytest.raises(ReviewError, match="end"):
        await built._reviewer.review(thread("7"), "u1", "a1", [])
    database.tables["prompts"].append(prompt("u1", "closing", "Say goodbye", id="end"))
    await built._reviewer.review(thread("7"), "u1", "a1", [])
    assert questions[0]["messages"][0]["content"].startswith("Say goodbye")


async def test_a_teacher_without_prompts_is_an_error(built):
    with pytest.raises(ReviewError, match="lesson 7"):
        await built._reviewer.review(thread("7"), "u3", "a1", [])


async def test_only_the_named_account_is_changed(built, database):
    first, second = database.tables["getcourse_accounts"]
    await built._accounts.set_processing("a1", True)
    for corrected in ("encrypted_password", "email", "subdomain"):
        await built._accounts.deactivate({**first, corrected: "before the correction"})
    assert await built._accounts.fetch("a1") == first
    await built._accounts.deactivate(first)
    assert await built._accounts.fetch("a1") is None
    assert first["is_currently_processing"]
    assert first["last_verification_status"] == "failed"
    assert second == {**ACCOUNT, "id": "a2"}
    assert [account["id"] for account in await built._accounts.fetch_active()] == ["a2"]


async def test_the_last_answered_message_is_kept_for_each_school(built, database):
    client = built._create_client(ACCOUNT, "password")
    assert client.base_url == "https://school.getcourse.ru/"
    state = client._state
    assert await state.get_last_message_id("school", "t1") is None
    await state.update_last_message_id("school", "t1", "m1")
    await state.update_last_message_id("school", "t1", "m2")
    await state.update_last_message_id("other", "t1", "m9")
    assert await state.get_last_message_id("school", "t1") == "m2"
    assert len(database.tables["bot_processing_state"]) == 2
