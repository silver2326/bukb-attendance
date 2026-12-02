# Portfolio MVP specification

Basketball club officers waste time manually tracking practice attendance. The smallest version is a mobile-friendly web page that records attendance through QR code check-ins.

## In scope

- An officer logs in, creates a practice or game for the current date and opens a QR check-in station.
- A student logs in with their own test account, opens the QR link and permits browser location access.
- The server validates the QR, checks proximity to the active station, and records the student and server timestamp once per date.
- The officer can see the updated attendance roster. The app returns a clear error for invalid or expired QR codes, missing location, an inactive station or out-of-range users.
- Existing late-fee calculations are shown as supporting attendance information, not a separate project goal.

## Out of scope

No new payment processing, AI/LLM features, native mobile apps, analytics dashboards or club management features are planned for the portfolio MVP. Existing budget, exemption and other administrative features remain in the application but are not required for the portfolio demo.

## Running the MVP

Follow README.md for a fresh local SQLite installation or a Podman container. Use fictional accounts and a new local database, not the live club database. The interface is primarily Korean; the README translates the relevant controls. For actual phone scanning, use a test deployment with HTTPS, or use a same-computer localhost demonstration as described in the README.

## Technology

Python 3.12, FastAPI, Uvicorn, SQLite locally, HTML/CSS/JavaScript, and the qrcode library. The existing production deployment optionally uses PostgreSQL and Render. No LLM is called by the application.

## Acceptance checks

1. A fresh clone starts using the README.
2. A scheduled event and active QR station allow a test student to check in.
3. The roster displays that student and their timestamp.
4. A second check-in does not create a duplicate; invalid or missing location and invalid QR input are rejected without crashing.
5. A real outside tester follows the README; their feedback is recorded as a GitHub issue and addressed in a pull request or reasoned response.

## Plan

Document the existing implementation on a feature branch, review the diff and merge through a PR. Then perform a clean-clone test, capture a working demo, and collect real tester feedback before making the follow-up PR. Testing and feedback are not claimed complete by this plan.
