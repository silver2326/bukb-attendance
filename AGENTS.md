# Coding agent instructions

- Use the existing Python/FastAPI backend and plain HTML, CSS and JavaScript frontend. Do not rewrite the app or introduce a new framework.
- Focus the portfolio scope on QR attendance: schedule, open QR, student check-in and roster confirmation.
- Preserve the existing live club workflows and database compatibility; avoid unrelated changes to fees, finance or exemptions.
- Use SQLite and fictional accounts for local tests. Never connect to or modify the live club database for portfolio testing.
- Do not commit real passwords, tokens, database URLs, .env files, student records or screenshots containing personal information. Keep .env.example limited to placeholders and non-secret settings.
- Document actual runtime defaults and any local overrides. Do not add an LLM or MODEL_URL because the app does not need a model.
- Handle invalid QR tokens, missing location and duplicate submissions gracefully. Retain the existing automated tests and add focused tests if changing behavior.
- Work on a named branch with descriptive commits; review the diff before merging through a pull request.
- Do not invent test results or outside-user feedback. Record real feedback in a GitHub issue and document the fix or rationale.
- Prefer simple, reproducible commands and small, reviewable changes. The human owner reviews and verifies the result.
