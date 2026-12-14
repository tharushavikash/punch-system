# PunchPoint — Attendance-only web application

Independent mobile-friendly attendance prototype. It does not connect to PeopleOS/PCBUILDERS.LK and contains no salary, payroll, bank, EPF/ETF, or deductions functionality. All data is created in its own SQLite database.

## Run locally (Windows, macOS or Linux)

Install Python 3.11 or newer. Extract the ZIP, then open a terminal in the `punch-system` folder.

```sh
python -m venv .venv
```

Activate it on Windows PowerShell: `.venv\Scripts\Activate.ps1` or macOS/Linux: `source .venv/bin/activate`.

```sh
python -m pip install -r requirements.txt
python setup_admin.py
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000. Use the admin code and password you chose. Add an employee, sign out, then sign in as that employee and clock in/out. No default credentials are supplied. The app creates `attendance.db` on first run.

## Features

- Employee and administrator roles; separate mobile-friendly dashboards.
- Server-timestamped clock-in/out, including multiple completed shifts and overnight shifts; only one open shift per employee.
- Employee's latest 30 time records; admin date filters and CSV exports.
- Employee account creation, activation/deactivation, password reset; audit log of sign-ins, punches, exports and account changes.
- Asia/Colombo time display; timestamps stored as Unix seconds. The on-screen ticking clock uses the device clock for display only; recorded times come from the server.
- Password hashing, session expiration, session revocation, CSRF checks, login throttling, security response headers.

## Scope and deployment

This is a locally tested MVP, not a production-certified HR system. It does not include GPS, fingerprint/face recognition, leave, shift schedules, late thresholds, break tracking, correction approval, password self-service, or automatic absences. 'No attendance today' includes employees who might be off duty; it is not an absence determination. Reports filter by clock-in date, not by splitting shifts at midnight. Audit logs are stored in the same database and are not tamper-proof. CSV is a plain attendance report, not a payroll input.

Before real staff use: obtain authorization, configure HTTPS (set `PUNCH_HTTPS=1` only when HTTPS is enabled), use a production ASGI deployment with a trusted reverse proxy, configure request-size and rate limits, secure the host and database, restrict admin access, set an attendance retention policy, provide employee notice, implement backups and recovery, review security and privacy, and test time/attendance policies. Do not expose the development server directly to the internet. Use `PUNCH_DB` to specify a protected persistent database location; back up SQLite using its backup API. If testing on a trusted LAN, bind to `0.0.0.0` and access the host's LAN IP, but do not transmit real credentials over plain HTTP. No third-party services are contacted by the app.

## Cloud deployment (Railway, Render, Fly.io, etc.)

The project includes a `Procfile` and `Dockerfile` configured for cloud hosting:

- Set `PUNCH_HTTPS=1` in your host's environment variables so session cookies require HTTPS.
- Set `PUNCH_DB` to a path on a persistent volume (e.g. `/data/attendance.db`) so SQLite data survives redeploys.
- Optionally set `PUNCH_ADMIN_CODE`, `PUNCH_ADMIN_PASSWORD` (12+ characters), and `PUNCH_ADMIN_NAME` to auto-create the first admin account on startup when no admin exists yet.

## Files

`app.py`: routes, auth, data model and attendance logic; `setup_admin.py`: first admin setup; `templates/`: HTML screens; `static/`: styling and clock; `requirements.txt`: dependencies; `test_app.py`: integration checks.

Run tests with `python -m pip install httpx` then `python -m unittest test_app.py`.
