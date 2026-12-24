# Homework review agent

Reads homework threads on the GetCourse learning platform, reviews each answer with a prompt written for that lesson and posts the feedback. Teachers manage prompts and accounts in a Chrome extension.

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

- **State per thread.** The last processed message ID is stored for each thread, so a restart continues from there.
- **Lesson-specific prompts** live in the database. Changing one does not need a deployment.
- **Credentials** are stored encrypted with AES and decrypted only in the worker.

## Run

Copy `.env.example` to `.env` and fill it in. `ENCRYPTION_KEY` must be 16, 24 or 32 bytes and match the backend that stores the accounts.

```sh
docker compose up --build
```

Without Docker, with Python 3.11 and Chrome:

```sh
python -m venv .venv
python -m pip install -r requirements.txt
python getcourse-reply-bot/main_async.py
```

Supabase must provide the `getcourse_accounts`, `prompts`, `course_variables` and `bot_processing_state` tables, access policies and the Edge Functions the extension calls. That backend is not included. The [extension README](getcourse-extension/README.md) covers its build.

```sh
python -m pip install -r requirements-dev.txt
python -m pytest
```

## Limits

- GetCourse is driven through its web page, so markup changes can break the worker.
- Google Docs and Sheets links are detected but not read.
- The worker downloads PDF links found in student messages. Run it on a network without access to internal services.
