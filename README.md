Basketball club officers waste time manually tracking practice attendance. The smallest version is a mobile-friendly web page that records attendance through QR code check-ins.

# BUKB — Boston University Korean Basketball Attendance

A mobile-friendly attendance tool with QR check-ins, proximity verification and an officer's attendance roster. This portfolio focuses on the check-in workflow; the existing club application also has schedule, exemption, fee and budget features.

## Prerequisites

- Git and Python 3.12 (recommended, matching the container).
- A modern browser with location permission. Browser geolocation requires HTTPS or a trusted localhost context.
- Podman only if using the container (on macOS, initialize/start its virtual machine if needed).
- No cloud account, API key or LLM is required for local SQLite testing.

## Run locally (without a container)

Clone the repository using an account with access. From a fresh clone, run these commands in a macOS/Linux shell:

```bash
git clone https://github.com/silver2326/bukb-attendance.git
cd bukb-attendance
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
unset DATABASE_URL
export REQUIRE_DATABASE_URL=false
export DATA_DIR="$(mktemp -d)"
export ADMIN_USERNAME=coach
export ADMIN_PASSWORD='LocalDemoOnly123!'
export COOKIE_SECURE=false
export MAX_DISTANCE_METERS=804.672
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open http://localhost:8000. Log in with `coach` / `LocalDemoOnly123!` (fictional local demo credentials only; never use them in production). A fresh temporary SQLite database is created automatically. Stop with Ctrl+C. To reuse demo data, retain the DATA_DIR path; otherwise use a new temporary directory on the next run.

## Run with a container

From the cloned repository, with Podman running:

```bash
podman build -f Dockerfile -t bukb-attendance .
podman run --rm -p 127.0.0.1:8000:8000 -e ADMIN_USERNAME=coach -e ADMIN_PASSWORD='LocalDemoOnly123!' -e COOKIE_SECURE=false -e MAX_DISTANCE_METERS=804.672 bukb-attendance
```

Open http://localhost:8000 and use the same demo login. Stop with Ctrl+C. The disposable container stores test data internally; it does not connect to the production database. Do not run both local servers on port 8000 at the same time.

## Example: record one QR attendance

1. Log in as the officer. In 연습 · 경기 일정 관리 (Schedule), register today's Boston date and a start time later today if you want an on-time example. Select 연습 (Practice), optionally enter a location, and save.
2. In 학생 개별 등록 (Add student), create a fictional student: name `Demo Player`, username `demo01`, password `DemoStudent123!`.
3. In 오늘의 QR 코드 (Today's QR), click QR 시작 (Start QR), grant location permission and keep this browser open.
4. Open the QR's encoded URL in a separate browser/profile (do not replace the admin session). For a same-computer demo, use a QR reader to decode the displayed QR or save its image and decode it locally; keep the URL on localhost. Log in as the demo student if prompted and grant location permission on the check-in page. If desktop location is unavailable, browser developer tools can simulate the same location in both test profiles. Use simulated location only on the local demo.
5. The student sees a check-in confirmation and the officer's 출석 명단 (Attendance roster) shows Demo Player and the recorded time. Refresh the roster if necessary.
6. Repeat the check-in with the same account: it must not create a second attendance entry. Try denying location permission to see an error/retry prompt.

Example input: a registered student, today's active QR, and a location at the station before the scheduled start. Example expected output: successful attendance with a server timestamp, $0 late fee, and one recorded roster entry. Actual output depends on the date, time, and location. This is an expected example, not a recorded test result.

For a physical phone demo, localhost links do not work across devices. Use a separately configured HTTPS test deployment with fictional accounts and an isolated database; do not share live admin credentials.

## Automated tests

In a separate terminal using the virtual environment, run:

```bash
source .venv/bin/activate
unset DATABASE_URL REQUIRE_DATABASE_URL
python -m pip install pytest httpx
python -m pytest -q
```

The suite includes QR check-ins, duplicate prevention, location rejection, custom event times, exemptions and finance behavior. Tests are separate from the manual clean-clone and outside-user verification required for the portfolio.

## Settings

Set environment variables before starting the server; shell values override app-level .env settings. DATABASE_URL should be exported in the shell or provided by the host/container because the database adapter is initialized before app-level .env loading. Never commit real credentials.

| Setting | Code default | Purpose |
| --- | --- | --- |
| DATA_DIR | `data/` (container: `/app/data`) | SQLite storage |
| DATABASE_URL | unset | Local SQLite; set a PostgreSQL connection URI for hosted data |
| REQUIRE_DATABASE_URL | false | Fail startup if a hosted database is required but absent |
| ADMIN_USERNAME | coach | Initial admin username |
| ADMIN_PASSWORD | unset | Initial admin password; generated locally if omitted, required for first PostgreSQL setup |
| TIME_ZONE | America/New_York | Server time zone |
| CHECKIN_START | 18:00 | Default event start |
| ON_TIME_THROUGH | 18:03 | Legacy grace setting; event-specific calculation uses three minutes |
| LATE_FEE_INTERVAL_MINUTES | 10 | Fee interval |
| LATE_FEE_DOLLARS | 3 | Fee per interval |
| MAX_DISTANCE_METERS | 10 | Proximity radius; demo commands and existing hosted config use 804.672 m (0.5 mile), matching UI |
| MAX_GPS_ACCURACY_METERS | 500 | Maximum reported location uncertainty |
| STATION_MAX_AGE_SECONDS | 180 | Maximum age of the active station location |
| COOKIE_SECURE | false/unset | Secure cookies are also enabled automatically for HTTPS |
| PORT | 8000 in Dockerfile | Container server port |

The example commands set the intended demo radius explicitly. The legacy compose.yaml contains different overrides and is not the recommended portfolio launch method. No MODEL_URL is needed.

## Source layout

- `app.py`: FastAPI routes, account authentication, QR validation, attendance and fee logic.
- `db_backend.py`: SQLite/PostgreSQL database adapter.
- `static/`: browser UI, JavaScript and styles.
- `tests/`: automated tests.
- `Dockerfile`: container build.
- `render.yaml`: existing optional hosted deployment configuration.
- `SPEC.md` and `AGENTS.md`: portfolio scope and coding-agent constraints.

## Optional hosted deployment (existing club application)

The existing deployment uses Render and an external PostgreSQL database (Supabase). Hosting is not required for the assignment. If deploying a separate test instance, set DATABASE_URL to that instance's database connection URI and set a strong ADMIN_PASSWORD in the hosting environment. The Render configuration requires DATABASE_URL and HTTPS cookies. Do not reuse the live club database for tests. On first login, add fictional members in the officer interface. The host's free-tier availability and database backups are operational considerations; export records as appropriate.

## Security and limitations

The app hashes passwords and stores session tokens in HTTP-only cookies; QR tokens are signed. Browser location is imperfect and browser/device restrictions are not a complete anti-fraud mechanism. The officer can handle GPS exceptions manually. Late fees use server time and the scheduled start with a three-minute grace period, extended to at least five minutes after a late first QR opening. The club UI is primarily Korean.

Do not commit credentials, .env, local database files or actual member records. The portfolio verification and screenshots must use fictional accounts. The owner must grant the instructor repository access before submission if the repository remains private.
