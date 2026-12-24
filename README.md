# Homework review agent

A Dockerized Python worker that reads homework threads on the GetCourse learning platform, parses PDF and DOCX submissions, runs an OpenAI grading workflow with a prompt written for that lesson and posts the feedback. Teachers manage prompts and accounts in a Chrome extension.

## How it works

```mermaid
flowchart LR
    E[Chrome extension] --> S[(Supabase: accounts, prompts, state)]
    S --> W[Async worker]
    W -->|Selenium| G[GetCourse threads]
    G --> P[Text, PDF and DOCX parsing]
    P --> O[OpenAI review]
    O --> G
    W -->|last processed message| S
```

- **Nothing unfinished reaches a student.** A missing prompt, a failed request or a cut-off model answer leaves the thread unanswered for the next cycle. The error goes to the log.
- **State per thread.** The last answered message is stored, so a restart does not answer it twice. If the state cannot be read, the account waits for the next cycle.
- **Clean stop.** On `SIGTERM` the worker finishes the replies in progress, starts no new ones and releases the accounts, so they can be edited in the extension.
- **Accounts are isolated.** One failing account does not stop the others. A failed reply does not stop the other threads. Only rejected credentials deactivate an account; a browser or network failure is retried.
- **Student links lead only to the internet.** The worker downloads PDF links from messages, but refuses to connect to private and local addresses, also after a redirect.
- **Lesson-specific prompts** live in the database. Changing one does not need a deployment.
- **Credentials** are stored encrypted with AES and decrypted only in the worker. The course login is sent to the course site only, not to addresses from a student's message.

| Module | Responsibility |
| --- | --- |
| [`worker.py`](getcourse-reply-bot/worker.py) | The cycle over accounts and threads |
| [`getcourse_client.py`](getcourse-reply-bot/getcourse_client.py) | The browser: login, download, reply |
| [`answers_page.py`](getcourse-reply-bot/answers_page.py) | HTML to typed threads |
| [`reviewer.py`](getcourse-reply-bot/reviewer.py) | The prompt and the model call |

## Run

Copy `.env.example` to `.env` and fill it in. `OPENAI_MODEL` is the model that writes the reviews; there is no default, because OpenAI retires models. `ENCRYPTION_KEY` must be 16, 24 or 32 bytes and match the backend that stores the accounts.

```sh
docker compose up --build
```

Without Docker, with Python 3.11 and Chrome:

```sh
python -m venv .venv
python -m pip install -r requirements.txt
python getcourse-reply-bot/worker.py
```

Supabase must provide the `getcourse_accounts`, `prompts`, `course_variables` and `bot_processing_state` tables, access policies and the Edge Functions the extension calls. That backend is not included. The [extension README](getcourse-extension/README.md) covers its build.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
cd getcourse-extension && npm test
```

The browser tests run a real headless Chrome against a local imitation of GetCourse.

## Limits

- GetCourse is driven through its web page, so markup changes can break the worker.
- GetCourse gives no error code for a login. If the login form is still shown after 15 seconds, the credentials count as rejected.
- Google Docs and Sheets links are detected but not read.
