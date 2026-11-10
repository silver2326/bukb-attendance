"""BUKB: QR + proximity attendance, with per-student accounts.

Run: uvicorn app:app --host 0.0.0.0 --port 8000
Production: serve over HTTPS; set DATABASE_URL to Supabase PostgreSQL.
"""
from __future__ import annotations

import csv
import json
import hashlib
import hmac
import io
import math
import os
import re
import secrets
import sqlite3
from db_backend import connect, USE_POSTGRES, POSTGRES_SCHEMA, INTEGRITY_ERRORS
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, time as dtime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import qrcode
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / 'static'

# Read local .env without third-party dependencies; real environment overrides it.
if (ROOT / '.env').exists():
    for line in (ROOT / '.env').read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, v = line.split('=', 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

if os.getenv('REQUIRE_DATABASE_URL', 'false').lower() == 'true' and not os.getenv('DATABASE_URL'):
    raise RuntimeError('DATABASE_URL must be configured to protect attendance records')

DATA = Path(os.getenv('DATA_DIR', str(ROOT / 'data'))).resolve()
DATA.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / 'courtcheck.sqlite3'
TIME_ZONE_NAME = os.getenv('TIME_ZONE', 'America/New_York')
TZ = ZoneInfo(TIME_ZONE_NAME)
START = os.getenv('CHECKIN_START', '18:00')
GRACE_END = os.getenv('ON_TIME_THROUGH', '18:03')
FEE_INTERVAL_MINUTES = int(os.getenv('LATE_FEE_INTERVAL_MINUTES', '10'))
FEE_PER_INTERVAL = int(os.getenv('LATE_FEE_DOLLARS', '3'))
END = '24:00'  # Attendance stays open until the calendar day ends. QR never rotates.
DIST_LIMIT = float(os.getenv('MAX_DISTANCE_METERS', '10'))
GPS_LIMIT = float(os.getenv('MAX_GPS_ACCURACY_METERS', '500'))
STATION_MAX_AGE = int(os.getenv('STATION_MAX_AGE_SECONDS', '180'))
EXEMPTION_DEADLINE = dtime(12, 0)  # 12:00 PM America/New_York, inclusive
EXEMPTION_ADVANCE_DAYS = 14  # Requests only for practice days up to 2 weeks ahead
COOKIE_NAME = 'courtcheck_session'
DEVICE_COOKIE = 'courtcheck_device'
SESSION_DAYS = 14
DEVICE_COOKIE_DAYS = 365

assert re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', START)
assert re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', GRACE_END)
assert START < GRACE_END
assert FEE_INTERVAL_MINUTES > 0 and FEE_PER_INTERVAL >= 0

app = FastAPI(title='BUKB Attendance', docs_url=None, redoc_url=None)


def now() -> datetime:
    return datetime.now(TZ)


def iso_now() -> str:
    return now().isoformat(timespec='seconds')


def window_bounds(today: date, start_time: str | None = None) -> tuple[datetime, datetime]:
    """Return the scheduled start and midnight end in Boston local time."""
    h1, m1 = map(int, (start_time or START).split(':'))
    return (datetime.combine(today, dtime(h1, m1), TZ),
            datetime.combine(today + timedelta(days=1), dtime(0, 0), TZ))


def window_open(current: datetime | None = None, start_time: str | None = None) -> bool:
    current = current or now()
    start, end = window_bounds(current.date(), start_time)
    return start <= current < end


def grace_end_time(today: date, start_time: str) -> str:
    """Every schedule gets its own three-minute on-time grace period."""
    start, _ = window_bounds(today, start_time)
    return (start + timedelta(minutes=3)).strftime('%H:%M')


def late_fee(current: datetime, station_started_at: str | None = None,
             start_time: str | None = None) -> int:
    """Charge $3 per started 10-minute block after the event-specific grace.

    The scheduled start always anchors the 10-minute blocks. The first QR opening
    after that start grants at least five additional fee-free minutes.
    """
    practice_start, _ = window_bounds(current.date(), start_time)
    grace = practice_start + timedelta(minutes=3)
    if station_started_at:
        started = datetime.fromisoformat(station_started_at)
        if started.tzinfo is None:
            started = started.replace(tzinfo=TZ)
        started = started.astimezone(TZ)
        if started.date() == current.date() and started > practice_start:
            grace = max(grace, started + timedelta(minutes=5))
    if current <= grace:
        return 0
    chunks = math.ceil((current - practice_start).total_seconds() / (60 * FEE_INTERVAL_MINUTES))
    return max(1, chunks) * FEE_PER_INTERVAL


def qr_window_open(current: datetime | None = None) -> bool:
    """Registered dates allow QR display and check-in anytime until midnight."""
    current = current or now()
    opened = datetime.combine(current.date(), dtime.min, TZ)
    closing = datetime.combine(current.date() + timedelta(days=1), dtime.min, TZ)
    return opened <= current < closing


def fee_info(current: datetime) -> dict:
    # Do not display a fee unless an event is scheduled and a QR is active.
    with db() as con:
        practice = con.execute('SELECT start_time FROM practices WHERE practice_date=?',
                               (current.date().isoformat(),)).fetchone()
        station = station_for_today(con) if practice else None
    fee = late_fee(current, station['started_at'], practice['start_time']) if station and practice else 0
    return {'fee_dollars': fee, 'is_late': fee > 0}


def db_connect():
    return connect(DB_PATH)


@contextmanager
def db():
    con = db_connect()
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 250_000)
    return 'pbkdf2$250000$' + salt.hex() + '$' + digest.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, rounds, salt, expected = stored.split('$')
        actual = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(actual, bytes.fromhex(expected))
    except (TypeError, ValueError):
        return False


def init_db():
    with db() as con:
        if USE_POSTGRES:
            con.executescript(POSTGRES_SCHEMA)
        else:
            con.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('admin','student')),
                password_hash TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                token_hash TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL REFERENCES users(id),
                expires_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS stations (
                attendance_date TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                qr_token_id TEXT,
                active INTEGER NOT NULL DEFAULT 1,
                lat REAL,
                lon REAL,
                gps_accuracy_m REAL,
                updated_at REAL,
                started_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                attendance_date TEXT NOT NULL,
                student_id INTEGER NOT NULL REFERENCES users(id),
                checked_at TEXT NOT NULL,
                method TEXT NOT NULL CHECK (method IN ('qr','manual')),
                distance_m REAL,
                accuracy_m REAL,
                note TEXT NOT NULL DEFAULT '',
                fee_dollars INTEGER NOT NULL DEFAULT 0,
                device_hash TEXT,
                fee_paid INTEGER NOT NULL DEFAULT 0,
                fee_paid_at TEXT,
                admin_excused INTEGER NOT NULL DEFAULT 0,
                UNIQUE(attendance_date, student_id)
            );
            CREATE INDEX IF NOT EXISTS idx_attendance_date ON attendance(attendance_date);
            CREATE TABLE IF NOT EXISTS budget_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_date TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('income','expense')),
                category TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                created_by INTEGER NOT NULL REFERENCES users(id),
                voided_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_budget_entries_date ON budget_entries(entry_date);
            CREATE TABLE IF NOT EXISTS attendance_edits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                attendance_date TEXT NOT NULL,
                student_id INTEGER NOT NULL REFERENCES users(id),
                admin_id INTEGER NOT NULL REFERENCES users(id),
                previous_state TEXT NOT NULL,
                new_state TEXT NOT NULL,
                reason TEXT NOT NULL,
                edited_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_attendance_edits_date ON attendance_edits(attendance_date);
            CREATE TABLE IF NOT EXISTS practices (
                practice_date TEXT PRIMARY KEY,
                location TEXT NOT NULL DEFAULT '',
                start_time TEXT NOT NULL DEFAULT '18:00',
                event_kind TEXT NOT NULL DEFAULT 'practice',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS exemptions (
                practice_date TEXT NOT NULL REFERENCES practices(practice_date),
                student_id INTEGER NOT NULL REFERENCES users(id),
                kind TEXT NOT NULL CHECK (kind IN ('absence','late')),
                reason TEXT NOT NULL DEFAULT '',
                requested_at TEXT NOT NULL,
                waived INTEGER NOT NULL DEFAULT 1,
                source TEXT NOT NULL DEFAULT 'student',
                PRIMARY KEY (practice_date, student_id)
            );
            CREATE INDEX IF NOT EXISTS idx_exemptions_student ON exemptions(student_id,practice_date);
        ''')
        if not USE_POSTGRES:
            migrate_legacy_sqlite(con)
        existing = con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
        if not existing:
            username = os.getenv('ADMIN_USERNAME', 'coach').strip().lower()
            configured_password = os.getenv('ADMIN_PASSWORD')
            if USE_POSTGRES and not configured_password:
                raise RuntimeError('ADMIN_PASSWORD must be configured before first deployment')
            password = configured_password or secrets.token_urlsafe(15)
            con.execute('INSERT INTO users (username,name,role,password_hash,created_at) VALUES (?,?,?,?,?)',
                        (username, '농구부 관리자', 'admin', hash_password(password), iso_now()))
            if configured_password:
                print(f'BUKB ADMIN CREATED: username={username} (password supplied via environment)')
            else:
                secret_file = DATA / 'INITIAL_ADMIN_LOGIN.txt'
                secret_file.write_text(f'Website admin credentials\nusername: {username}\npassword: {password}\n', encoding='utf-8')
                try:
                    secret_file.chmod(0o600)
                except OSError:
                    pass
                print(f'\nBUKB ADMIN LOGIN: username={username}, password={password}\n')

def migrate_legacy_sqlite(con):
    # QR token is stable for the whole day even when a new device owns GPS.
    practice_cols = {r['name'] for r in con.execute('PRAGMA table_info(practices)')}
    if 'start_time' not in practice_cols:
        con.execute("ALTER TABLE practices ADD COLUMN start_time TEXT NOT NULL DEFAULT '18:00'")
    if 'event_kind' not in practice_cols:
        con.execute("ALTER TABLE practices ADD COLUMN event_kind TEXT NOT NULL DEFAULT 'practice'")
    station_cols = {r['name'] for r in con.execute('PRAGMA table_info(stations)')}
    if 'qr_token_id' not in station_cols:
        con.execute('ALTER TABLE stations ADD COLUMN qr_token_id TEXT')
    con.execute('UPDATE stations SET qr_token_id=session_id WHERE qr_token_id IS NULL')
    # Existing installations may contain a legacy permanent browser binding.
    # Remove that restriction; only the same-day browser check below remains.
    con.execute('DROP INDEX IF EXISTS one_registered_device_per_student')
    user_cols = {r['name'] for r in con.execute('PRAGMA table_info(users)')}
    if 'registered_device_hash' in user_cols:
        con.execute('UPDATE users SET registered_device_hash=NULL WHERE registered_device_hash IS NOT NULL')
    cols = {r['name'] for r in con.execute('PRAGMA table_info(attendance)')}
    if 'fee_dollars' not in cols:
        con.execute('ALTER TABLE attendance ADD COLUMN fee_dollars INTEGER NOT NULL DEFAULT 0')
    if 'device_hash' not in cols:
        con.execute('ALTER TABLE attendance ADD COLUMN device_hash TEXT')
    for column, definition in [('fee_paid', 'INTEGER NOT NULL DEFAULT 0'),
                                ('fee_paid_at', 'TEXT'),
                                ('admin_excused', 'INTEGER NOT NULL DEFAULT 0')]:
        if column not in cols:
            con.execute(f'ALTER TABLE attendance ADD COLUMN {column} {definition}')
    notice_cols = {r['name'] for r in con.execute('PRAGMA table_info(exemptions)')}
    if 'waived' not in notice_cols:
        con.execute('ALTER TABLE exemptions ADD COLUMN waived INTEGER NOT NULL DEFAULT 1')
    if 'source' not in notice_cols:
        con.execute("ALTER TABLE exemptions ADD COLUMN source TEXT NOT NULL DEFAULT 'student'")
    con.execute('''CREATE UNIQUE INDEX IF NOT EXISTS one_device_per_day
                   ON attendance(attendance_date,device_hash) WHERE device_hash IS NOT NULL''')

init_db()

# The QR signing key lives in PostgreSQL, so fixed daily codes remain valid
# through Render sleep/wake cycles. Local dev keeps its original secret file.
if USE_POSTGRES:
    with db() as con:
        con.execute("INSERT INTO app_settings (key, value) VALUES ('qr_signing_key', ?) "
                    "ON CONFLICT (key) DO NOTHING", (secrets.token_hex(32),))
        qr_key = con.execute("SELECT value FROM app_settings WHERE key='qr_signing_key'").fetchone()['value']
    SIGN_KEY = bytes.fromhex(qr_key)
else:
    SECRET_PATH = DATA / 'qr_secret.key'
    if not SECRET_PATH.exists():
        try:
            with SECRET_PATH.open('x', encoding='ascii') as f:
                f.write(secrets.token_hex(32))
        except FileExistsError:
            pass
    try:
        SECRET_PATH.chmod(0o600)
    except OSError:
        pass
    SIGN_KEY = bytes.fromhex(SECRET_PATH.read_text(encoding='ascii').strip())


def require_login(req: Request, role: str | None = None):
    token = req.cookies.get(COOKIE_NAME)
    if not token:
        raise HTTPException(401, '로그인이 필요합니다.')
    digest = hashlib.sha256(token.encode()).hexdigest()
    with db() as con:
        row = con.execute('''SELECT u.id, u.username, u.name, u.role, u.active,
                            s.id AS sid, s.expires_at
                            FROM sessions s JOIN users u ON s.user_id=u.id
                            WHERE s.token_hash=?''', (digest,)).fetchone()
    if not row or not row['active'] or row['expires_at'] <= iso_now():
        raise HTTPException(401, '로그인 세션이 만료되었습니다.')
    if role and row['role'] != role:
        raise HTTPException(403, '접근 권한이 없습니다.')
    return row


def identify_device(req: Request) -> tuple[str, str | None]:
    raw = req.cookies.get(DEVICE_COOKIE, '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', raw):
        raw = secrets.token_urlsafe(40)
        return hashlib.sha256(raw.encode()).hexdigest(), raw
    return hashlib.sha256(raw.encode()).hexdigest(), None


def browser_device_hash(req: Request) -> str:
    # Anonymous browser token for daily check-in limit, not account binding.
    raw = req.cookies.get(DEVICE_COOKIE, '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{32,100}', raw):
        raise HTTPException(403, '브라우저 확인 정보가 없습니다. 다시 로그인해 주세요.')
    return hashlib.sha256(raw.encode()).hexdigest()


def date_str(value: str | None) -> str:
    if value is None:
        return now().date().isoformat()
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise HTTPException(400, '날짜 형식은 YYYY-MM-DD여야 합니다.')


def coords_valid(lat: float, lon: float, accuracy: float):
    if not (math.isfinite(lat) and math.isfinite(lon) and math.isfinite(accuracy)):
        raise HTTPException(400, '위치 정보가 올바르지 않습니다.')
    if not (-90 <= lat <= 90 and -180 <= lon <= 180 and 0 <= accuracy <= 10000):
        raise HTTPException(400, '위치 정보가 올바르지 않습니다.')
    if accuracy > GPS_LIMIT:
        raise HTTPException(422, f'위치 오차가 약 ±{accuracy:.0f}m로 너무 큽니다. 휴대폰의 정확한 위치 사용을 켜고 다시 시도하세요. (최대 ±{GPS_LIMIT:g}m)')


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r1, r2 = math.radians(lat1), math.radians(lat2)
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat/2)**2 + math.cos(r1)*math.cos(r2)*math.sin(dlon/2)**2
    return 6371000 * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))


def sign_qr(attendance_date: str, station_id: str) -> str:
    """One fixed QR code per day, invalidated by stopping/restarting the station."""
    payload = f'{attendance_date}.{station_id}'
    sig = hmac.new(SIGN_KEY, payload.encode(), hashlib.sha256).hexdigest()[:32]
    return f'{payload}.{sig}'


def verify_qr(token: str, current: datetime, station_id: str):
    if len(token) > 230 or len(token.split('.')) != 3:
        raise HTTPException(400, 'QR 코드가 올바르지 않습니다.')
    expected = sign_qr(current.date().isoformat(), station_id)
    if not hmac.compare_digest(expected, token):
        raise HTTPException(400, '오늘의 출석 QR이 아닙니다. 현재 QR을 다시 스캔해 주세요.')


def station_for_today(con):
    return con.execute('SELECT * FROM stations WHERE attendance_date=?', (now().date().isoformat(),)).fetchone()


def station_live(row, current: datetime) -> bool:
    return bool(row and row['active'] and row['updated_at'] is not None
                and 0 <= current.timestamp() - row['updated_at'] <= STATION_MAX_AGE)


def browser_root(req: Request) -> str:
    # Reverse proxies must preserve Host and forward HTTPS correctly.
    return str(req.base_url).rstrip('/')


class LoginPayload(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class GeoPayload(BaseModel):
    lat: float
    lon: float
    accuracy: float


class CheckinPayload(GeoPayload):
    token: str = Field(min_length=1, max_length=250)


class StudentPayload(BaseModel):
    username: str = Field(min_length=2, max_length=40)
    name: str = Field(min_length=1, max_length=100)
    password: str | None = Field(default=None, max_length=100)


class ImportPayload(BaseModel):
    csv_text: str = Field(min_length=1, max_length=40000)


class ManualPayload(BaseModel):
    student_id: int
    attendance_date: str | None = None
    note: str = Field(min_length=2, max_length=250)


class AttendanceEditPayload(BaseModel):
    attendance_date: str
    status: Literal['on_time', 'late', 'excused', 'absent']
    fee_dollars: int = Field(default=0, ge=0, le=10000)
    reason: str = Field(min_length=2, max_length=250)


class FinePaymentPayload(BaseModel):
    attendance_date: str
    student_id: int
    paid: bool


class BudgetEntryPayload(BaseModel):
    entry_date: str
    kind: Literal['income', 'expense']
    category: str = Field(min_length=1, max_length=80)
    amount_cents: int = Field(gt=0, le=100000000)
    note: str = Field(default='', max_length=250)


class PracticePayload(BaseModel):
    practice_date: str
    location: str = Field(default='', max_length=120)
    start_time: str = Field(default='18:00', max_length=5, pattern='^([01][0-9]|2[0-3]):[0-5][0-9]$')
    event_kind: Literal['practice', 'game'] = 'practice'


class ExemptionPayload(BaseModel):
    practice_date: str
    kind: Literal['absence', 'late']
    reason: str = Field(default='', max_length=250)


class AdminNoticePayload(ExemptionPayload):
    student_id: int
    waived: bool


def is_practice_day(con, day: str) -> bool:
    return bool(con.execute('SELECT 1 FROM practices WHERE practice_date=?', (day,)).fetchone())


def exemption_open(practice_day: str, current: datetime | None = None) -> bool:
    """Accept notice up to two weeks ahead, until noon on practice day (Boston time)."""
    current = current or now()
    practice_date = date.fromisoformat(practice_day)
    days_until = (practice_date - current.date()).days
    deadline = datetime.combine(practice_date, EXEMPTION_DEADLINE, TZ)
    return 0 <= days_until <= EXEMPTION_ADVANCE_DAYS and current <= deadline


def exemption_record(con, student_id: int, day: str):
    return con.execute('SELECT kind,reason,requested_at,source FROM exemptions WHERE practice_date=? AND student_id=? AND waived=1',
                       (day, student_id)).fetchone()


LOGIN_FAILS: dict[str, list[float]] = {}


@app.get('/')
def homepage():
    return FileResponse(STATIC / 'index.html')


@app.get('/admin')
def admin_page():
    return FileResponse(STATIC / 'admin.html')


@app.get('/student')
def student_page():
    return FileResponse(STATIC / 'student.html')


@app.get('/scan')
def scan_page():
    return FileResponse(STATIC / 'scan.html')


@app.get('/static/{filename}')
def static_file(filename: str):
    if filename not in {'style.css', 'app.js', 'bukb-logo.svg', 'bukb-logo.png'}:
        raise HTTPException(404, '파일을 찾을 수 없습니다.')
    path = STATIC / filename
    if not path.is_file():
        raise HTTPException(404, '파일을 찾을 수 없습니다.')
    return FileResponse(path)


@app.get('/api/public/config')
def config():
    current = now()
    with db() as con:
        practice = con.execute('SELECT start_time,event_kind FROM practices WHERE practice_date=?',
                               (current.date().isoformat(),)).fetchone()
        scheduled = bool(practice)
        station = station_for_today(con) if scheduled else None
    scheduled_start = practice['start_time'] if practice else START
    _, closing = window_bounds(current.date(), scheduled_start)
    opens_at = datetime.combine(current.date(), dtime.min, TZ)
    return dict(now=current.isoformat(timespec='seconds'), time_zone=TIME_ZONE_NAME,
                start=scheduled_start, grace_end=grace_end_time(current.date(), scheduled_start), end=END,
                event_kind=practice['event_kind'] if practice else None,
                open=scheduled and qr_window_open(current),
                practice_today=scheduled, opens_at=opens_at.isoformat(), closes_at=closing.isoformat(),
                interval_minutes=FEE_INTERVAL_MINUTES, fee_per_interval=FEE_PER_INTERVAL,
                current_fee=late_fee(current,station['started_at'],scheduled_start) if station else 0,
                exemption_deadline='12:00',
                exemption_advance_days=EXEMPTION_ADVANCE_DAYS, distance_limit_m=DIST_LIMIT,
                max_accuracy_m=GPS_LIMIT)


@app.post('/api/login')
def login(payload: LoginPayload, req: Request):
    ip = req.client.host if req.client else 'unknown'
    recent = [t for t in LOGIN_FAILS.get(ip, []) if time.monotonic()-t < 600]
    LOGIN_FAILS[ip] = recent
    if len(recent) >= 8:
        raise HTTPException(429, '로그인 시도가 너무 많습니다. 잠시 후 다시 시도하세요.')
    username = payload.username.strip().lower()
    new_device_cookie = None
    with db() as con:
        user = con.execute('SELECT * FROM users WHERE username=? AND active=1', (username,)).fetchone()
        if not user or not verify_password(payload.password, user['password_hash']):
            LOGIN_FAILS[ip].append(time.monotonic())
            raise HTTPException(401, '아이디 또는 비밀번호가 올바르지 않습니다.')
        # A student may sign in from any browser. Anonymous browser ID is used
        # only to prevent multiple different student check-ins on one calendar day.
        if user['role'] == 'student':
            _, new_device_cookie = identify_device(req)
        LOGIN_FAILS.pop(ip, None)
        raw = secrets.token_urlsafe(36)
        sid = secrets.token_hex(16)
        expiry = (now()+timedelta(days=SESSION_DAYS)).isoformat(timespec='seconds')
        con.execute('INSERT INTO sessions (id, token_hash, user_id, expires_at) VALUES (?,?,?,?)',
                    (sid, hashlib.sha256(raw.encode()).hexdigest(), user['id'], expiry))
    resp = JSONResponse(dict(ok=True, user=dict(id=user['id'], name=user['name'], username=user['username'], role=user['role'])))
    secure = os.getenv('COOKIE_SECURE', '').lower() == 'true' or req.url.scheme == 'https'
    resp.set_cookie(COOKIE_NAME, raw, httponly=True, secure=secure, samesite='lax',
                    max_age=SESSION_DAYS*86400, path='/')
    if new_device_cookie:
        resp.set_cookie(DEVICE_COOKIE, new_device_cookie, httponly=True, secure=secure,
                        samesite='lax', max_age=DEVICE_COOKIE_DAYS*86400, path='/')
    return resp

@app.post('/api/logout')
def logout(req: Request):
    token = req.cookies.get(COOKIE_NAME)
    if token:
        with db() as con:
            con.execute('DELETE FROM sessions WHERE token_hash=?', (hashlib.sha256(token.encode()).hexdigest(),))
    resp = JSONResponse({'ok': True})
    resp.delete_cookie(COOKIE_NAME, path='/')
    # Keep the browser token to reject a different student's check-in on the same day.
    return resp


@app.get('/api/me')
def me(req: Request):
    user = require_login(req)
    return dict(id=user['id'], name=user['name'], username=user['username'], role=user['role'])


@app.get('/api/student/status')
def student_status(req: Request):
    user = require_login(req, 'student')
    today = now().date().isoformat()
    with db() as con:
        row = con.execute('SELECT * FROM attendance WHERE student_id=? AND attendance_date=?',
                          (user['id'], today)).fetchone()
        exemption = exemption_record(con, user['id'], today)
    result = config()
    if exemption and not row:
        result['current_fee'] = 0
    return dict(checkin=dict(row) if row else None,
                exemption=dict(exemption) if exemption else None, **result)


@app.get('/api/student/practices')
def student_practices(req: Request):
    user = require_login(req, 'student')
    today = now().date().isoformat()
    with db() as con:
        rows = con.execute('''SELECT p.practice_date, p.location, p.start_time, p.event_kind,
                                    e.kind AS exemption_kind, e.reason AS exemption_reason,
                                    e.requested_at AS exemption_requested_at,
                                    e.waived AS exemption_waived, e.source AS exemption_source,
                                    a.checked_at, a.fee_dollars
                              FROM practices p
                              LEFT JOIN exemptions e ON e.practice_date=p.practice_date AND e.student_id=?
                              LEFT JOIN attendance a ON a.attendance_date=p.practice_date AND a.student_id=?
                              WHERE p.practice_date>=? ORDER BY p.practice_date LIMIT 120''',
                           (user['id'], user['id'], today)).fetchall()
    return [{**dict(r), 'can_request': exemption_open(r['practice_date']),
             'request_too_early': (date.fromisoformat(r['practice_date'])-now().date()).days > EXEMPTION_ADVANCE_DAYS}
            for r in rows]


@app.get('/api/student/exemptions')
def student_exemptions(req: Request):
    user = require_login(req, 'student')
    with db() as con:
        rows = con.execute('''SELECT e.practice_date,e.kind,e.reason,e.requested_at,e.waived,e.source,p.location,p.start_time,p.event_kind,
                                    a.checked_at, a.fee_dollars
                              FROM exemptions e JOIN practices p ON e.practice_date=p.practice_date
                              LEFT JOIN attendance a ON a.attendance_date=e.practice_date AND a.student_id=e.student_id
                              WHERE e.student_id=? ORDER BY e.practice_date DESC LIMIT 100''',
                           (user['id'],)).fetchall()
    return [dict(r) for r in rows]


@app.post('/api/student/exemptions')
def submit_exemption(payload: ExemptionPayload, req: Request):
    user = require_login(req, 'student')
    day = date_str(payload.practice_date)
    current = now()  # Deadline always uses server time in Boston, not browser time.
    if not exemption_open(day, current):
        raise HTTPException(403, '면제 신청은 연습일 2주 전부터 당일 오후 12:00까지만 가능합니다.')
    with db() as con:
        practice = con.execute('SELECT practice_date FROM practices WHERE practice_date=?', (day,)).fetchone()
        if not practice:
            raise HTTPException(404, '등록된 연습 일정이 아닙니다. 관리자에게 확인해 주세요.')
        existing = con.execute('SELECT id FROM attendance WHERE attendance_date=? AND student_id=?',
                               (day, user['id'])).fetchone()
        if existing:
            raise HTTPException(409, '이미 출석한 날짜에는 면제 신청을 변경할 수 없습니다.')
        existing_notice = con.execute('SELECT source FROM exemptions WHERE practice_date=? AND student_id=?', (day, user['id'])).fetchone()
        if existing_notice and existing_notice['source']=='admin':
            raise HTTPException(409, '관리자가 대신 등록한 연락 내역입니다. 변경은 관리자에게 요청해 주세요.')
        con.execute('''INSERT INTO exemptions (practice_date,student_id,kind,reason,requested_at)
                       VALUES (?,?,?,?,?) ON CONFLICT (practice_date,student_id)
                       DO UPDATE SET kind=excluded.kind,reason=excluded.reason,requested_at=excluded.requested_at''',
                    (day, user['id'], payload.kind, payload.reason.strip(), current.isoformat(timespec='seconds')))
    return {'ok': True, 'auto_approved': True, 'kind': payload.kind, 'practice_date': day,
            'requested_at': current.isoformat(timespec='seconds')}


@app.delete('/api/student/exemptions/{practice_date}')
def cancel_exemption(practice_date: str, req: Request):
    user = require_login(req, 'student')
    day = date_str(practice_date)
    if not exemption_open(day):
        raise HTTPException(403, '면제 신청은 연습일 2주 전부터 당일 오후 12:00까지만 변경·취소할 수 있습니다.')
    with db() as con:
        removed = con.execute("DELETE FROM exemptions WHERE practice_date=? AND student_id=? AND source='student'",
                              (day, user['id'])).rowcount
        if not removed:
            raise HTTPException(404, '취소할 면제 신청이 없습니다.')
    return {'ok': True}


@app.get('/api/student/history')
def student_history(req: Request):
    user = require_login(req, 'student')
    with db() as con:
        rows = con.execute('''SELECT attendance_date, checked_at, method, distance_m, fee_dollars, admin_excused, fee_paid
                              FROM attendance WHERE student_id=? ORDER BY attendance_date DESC LIMIT 30''',
                           (user['id'],)).fetchall()
    return [dict(x) for x in rows]


@app.post('/api/checkin')
def checkin(payload: CheckinPayload, req: Request):
    user = require_login(req, 'student')
    current = now()  # Fees use SERVER time, never time supplied by the browser.
    if not qr_window_open(current):
        raise HTTPException(403, 'QR 출석은 등록된 연습·경기 날짜에 자정까지 가능합니다.')
    device_digest = browser_device_hash(req)
    coords_valid(payload.lat, payload.lon, payload.accuracy)
    with db() as con:
        practice = con.execute('SELECT start_time FROM practices WHERE practice_date=?',
                               (current.date().isoformat(),)).fetchone()
        if not practice:
            raise HTTPException(403, '오늘은 등록된 연습·경기 일정이 없어 QR 출석과 지각비가 발생하지 않습니다.')
        existing = con.execute('SELECT * FROM attendance WHERE student_id=? AND attendance_date=?',
                               (user['id'], current.date().isoformat())).fetchone()
        if existing:
            return {'ok': True, 'duplicate': True, 'checked_at': existing['checked_at'],
                    'fee_dollars': existing['fee_dollars']}
        other = con.execute('''SELECT student_id FROM attendance
                               WHERE attendance_date=? AND device_hash=?''',
                            (current.date().isoformat(), device_digest)).fetchone()
        if other:
            raise HTTPException(409, '이 브라우저에서는 오늘 이미 다른 계정으로 출석했습니다. 본인 기기로 출석해 주세요.')
        station = station_for_today(con)
        if not station or not station_live(station, current):
            raise HTTPException(409, '관리자의 QR 표시 기기 위치가 최신이 아닙니다. 관리자에게 알려주세요.')
        verify_qr(payload.token, current, station['qr_token_id'] or station['session_id'])
        dist = haversine(station['lat'], station['lon'], payload.lat, payload.lon)
        if dist > DIST_LIMIT:
            raise HTTPException(403, f'QR 표시 기기에서 약 {dist:.1f}m 떨어진 것으로 확인되었습니다. {DIST_LIMIT:g}m 이내에서 다시 시도하세요.')
        exemption = exemption_record(con, user['id'], current.date().isoformat())
        fee = 0 if exemption else late_fee(current, station['started_at'], practice['start_time'])
        try:
            con.execute('''INSERT INTO attendance
                           (attendance_date,student_id,checked_at,method,distance_m,accuracy_m,fee_dollars,device_hash)
                           VALUES (?,?,?,?,?,?,?,?)''',
                        (current.date().isoformat(), user['id'], current.isoformat(timespec='seconds'),
                         'qr', round(dist, 2), payload.accuracy, fee, device_digest))
        except INTEGRITY_ERRORS:
            # Unique indexes protect against concurrent submissions as well.
            raise HTTPException(409, '오늘 이미 출석했거나 이 브라우저에서 다른 학생이 출석했습니다.')
    return {'ok': True, 'duplicate': False, 'distance_m': round(dist, 1),
            'checked_at': current.isoformat(timespec='seconds'), 'fee_dollars': fee}


@app.get('/api/admin/overview')
def admin_overview(req: Request, date: str | None = None):
    user = require_login(req, 'admin')
    d = date_str(date)
    current = now()
    with db() as con:
        roster = con.execute('''SELECT u.id, u.name, u.username, a.checked_at, a.method,
                                  a.distance_m, a.note, a.fee_dollars,
                                  a.fee_paid, a.fee_paid_at, a.admin_excused,
                                  e.kind AS exemption_kind, e.reason AS exemption_reason,
                                  e.requested_at AS exemption_requested_at,
                                  e.waived AS exemption_waived, e.source AS exemption_source
                                  FROM users u LEFT JOIN attendance a
                                  ON a.student_id=u.id AND a.attendance_date=?
                                  LEFT JOIN exemptions e ON e.student_id=u.id AND e.practice_date=?
                                  WHERE u.role='student' AND u.active=1 ORDER BY u.name COLLATE NOCASE''', (d,d)).fetchall()
        station = station_for_today(con)
        selected_schedule = con.execute('SELECT start_time,event_kind FROM practices WHERE practice_date=?', (d,)).fetchone()
        today_schedule = con.execute('SELECT start_time,event_kind FROM practices WHERE practice_date=?',
                                     (current.date().isoformat(),)).fetchone()
        selected_practice = bool(selected_schedule)
        today_practice = bool(today_schedule)
    station_owner = bool(station and station['session_id'] == user['sid'])
    live = station_live(station, current)
    students = [dict(r) for r in roster]
    return dict(date=d, today=current.date().isoformat(), now=current.isoformat(timespec='seconds'),
                open=today_practice and qr_window_open(current), practice_today=today_practice,
                selected_practice=selected_practice,
                selected_start=selected_schedule['start_time'] if selected_schedule else None,
                selected_kind=selected_schedule['event_kind'] if selected_schedule else None,
                start=today_schedule['start_time'] if today_schedule else START,
                grace_end=grace_end_time(current.date(), today_schedule['start_time'] if today_schedule else START),
                end=END,
                interval_minutes=FEE_INTERVAL_MINUTES, fee_per_interval=FEE_PER_INTERVAL,
                station_active=bool(station and station['active']), station_owner=station_owner,
                station_live=live, station_accuracy_m=station['gps_accuracy_m'] if station and live else None,
                station_age_s=round(current.timestamp()-station['updated_at']) if station and station['updated_at'] else None,
                qr_available=today_practice and qr_window_open(current) and live,
                qr_version=(hashlib.sha256(((station['qr_token_id'] or station['session_id'])+current.date().isoformat()).encode()).hexdigest()[:12] if station else None),
                students=students,
                total=len(students), present=sum(1 for r in students if r['checked_at']),
                excused=sum(1 for r in students if (r['exemption_kind'] and r['exemption_waived']) or r['admin_excused']),
                unexcused_absent=sum(1 for r in students if not r['checked_at'] and not (r['exemption_kind']=='absence' and r['exemption_waived'])) if selected_practice else 0,
                total_fees=sum(r['fee_dollars'] or 0 for r in students),
                fees_paid=sum((r['fee_dollars'] or 0) for r in students if r['fee_paid']),
                fees_unpaid=sum((r['fee_dollars'] or 0) for r in students if not r['fee_paid']))


@app.get('/api/admin/practices')
def admin_practices(req: Request):
    require_login(req, 'admin')
    with db() as con:
        rows = con.execute('''SELECT p.practice_date,p.location,p.start_time,p.event_kind,
                                    (SELECT COUNT(*) FROM exemptions e WHERE e.practice_date=p.practice_date) AS notice_count
                              FROM practices p ORDER BY p.practice_date DESC LIMIT 200''').fetchall()
    return [dict(r) for r in rows]


@app.post('/api/admin/practices')
def save_practice(payload: PracticePayload, req: Request):
    require_login(req, 'admin')
    day = date_str(payload.practice_date)
    with db() as con:
        con.execute('''INSERT INTO practices(practice_date,location,start_time,event_kind,created_at)
                       VALUES(?,?,?,?,?)
                       ON CONFLICT (practice_date) DO UPDATE SET
                       location=excluded.location,start_time=excluded.start_time,event_kind=excluded.event_kind''',
                    (day, payload.location.strip(), payload.start_time, payload.event_kind, iso_now()))
    return {'ok': True, 'practice_date': day}


@app.delete('/api/admin/practices/{practice_date}')
def remove_practice(practice_date: str, req: Request):
    require_login(req, 'admin')
    day = date_str(practice_date)
    with db() as con:
        requested = con.execute('SELECT COUNT(*) FROM exemptions WHERE practice_date=?', (day,)).fetchone()[0]
        if requested:
            raise HTTPException(409, '면제 신청이 있는 일정은 삭제할 수 없습니다. 관리자에게 별도 문의해 주세요.')
        existing = con.execute('SELECT COUNT(*) FROM attendance WHERE attendance_date=?', (day,)).fetchone()[0]
        if existing:
            raise HTTPException(409, '출석 기록이 있는 일정은 삭제할 수 없습니다.')
        removed = con.execute('DELETE FROM practices WHERE practice_date=?', (day,)).rowcount
        if not removed:
            raise HTTPException(404, '해당 연습 일정이 없습니다.')
    return {'ok': True}


@app.get('/api/admin/exemptions')
def admin_exemptions(req: Request):
    require_login(req, 'admin')
    with db() as con:
        rows = con.execute('''SELECT e.practice_date,e.kind,e.reason,e.requested_at,e.waived,e.source,e.student_id,
                                    u.name,u.username,p.location,p.start_time,p.event_kind,a.checked_at,a.fee_dollars
                              FROM exemptions e JOIN users u ON u.id=e.student_id
                              JOIN practices p ON p.practice_date=e.practice_date
                              LEFT JOIN attendance a ON a.attendance_date=e.practice_date AND a.student_id=e.student_id
                              WHERE u.active=1 ORDER BY e.practice_date DESC,e.requested_at DESC LIMIT 500''').fetchall()
    return [dict(r) for r in rows]


@app.post('/api/admin/exemptions/manual')
def admin_record_notice(payload: AdminNoticePayload, req: Request):
    admin = require_login(req, 'admin')
    day = date_str(payload.practice_date)
    with db() as con:
        if not is_practice_day(con, day):
            raise HTTPException(404, '등록된 연습 일정만 선택할 수 있습니다.')
        student = con.execute("SELECT id FROM users WHERE id=? AND role='student' AND active=1",
                              (payload.student_id,)).fetchone()
        if not student:
            raise HTTPException(404, '학생을 찾을 수 없습니다.')
        existing = con.execute('SELECT kind,reason,waived,source FROM exemptions WHERE practice_date=? AND student_id=?',
                               (day, payload.student_id)).fetchone()
        attendance = con.execute('SELECT * FROM attendance WHERE attendance_date=? AND student_id=?',
                                 (day, payload.student_id)).fetchone()
        if payload.waived and attendance and attendance['fee_paid'] and attendance['fee_dollars'] > 0:
            raise HTTPException(409, '이미 수납된 지각비가 있습니다. 먼저 수납 체크를 해제해 주세요.')
        if existing and existing['source']=='student' and not payload.waived:
            raise HTTPException(409, '학생이 기한 내 직접 신청한 면제는 기한 후 연락으로 덮어쓸 수 없습니다.')
        con.execute('''INSERT INTO exemptions(practice_date,student_id,kind,reason,requested_at,waived,source)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(practice_date,student_id)
                       DO UPDATE SET kind=excluded.kind,reason=excluded.reason,requested_at=excluded.requested_at,
                                     waived=excluded.waived,source=excluded.source''',
                    (day,payload.student_id,payload.kind,payload.reason.strip(),iso_now(),int(payload.waived),'admin'))
        if payload.waived and attendance and attendance['fee_dollars']:
            con.execute('UPDATE attendance SET fee_dollars=0 WHERE id=?', (attendance['id'],))
        add_attendance_audit(con,admin['id'],day,payload.student_id,
                             dict(existing) if existing else {},
                             {'kind':payload.kind,'waived':payload.waived,'source':'admin'},
                             '관리자 사전 연락 등록 / '+('면제' if payload.waived else '기한 후 연락'))
    return {'ok':True,'waived':payload.waived,'kind':payload.kind,'practice_date':day}


@app.post('/api/admin/start')
def start_station(payload: GeoPayload, req: Request):
    user = require_login(req, 'admin')
    coords_valid(payload.lat, payload.lon, payload.accuracy)
    current = now()
    _, closing = window_bounds(current.date())
    if not qr_window_open(current):
        raise HTTPException(403, 'QR은 등록된 연습·경기 날짜에 언제든 열 수 있습니다.')
    with db() as con:
        if not is_practice_day(con, current.date().isoformat()):
            raise HTTPException(403, '오늘은 등록된 연습 일정이 없습니다. 먼저 연습 일정을 등록해 주세요.')
        # Each device pressing QR Start becomes the latest GPS anchor.
        # The QR token ID and original start time remain unchanged all day.
        con.execute('''INSERT INTO stations
                       (attendance_date,session_id,qr_token_id,active,lat,lon,gps_accuracy_m,updated_at,started_at)
                       VALUES (?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(attendance_date) DO UPDATE SET
                       session_id=excluded.session_id, active=1,
                       lat=excluded.lat, lon=excluded.lon, gps_accuracy_m=excluded.gps_accuracy_m,
                       updated_at=excluded.updated_at, started_at=stations.started_at''',
                    (current.date().isoformat(), user['sid'], secrets.token_hex(16), 1,
                     payload.lat, payload.lon, payload.accuracy,
                     current.timestamp(), current.isoformat(timespec='seconds')))
    return {'ok': True, 'mode': 'owner',
            'message': '이 기기가 최신 QR 위치 기준으로 설정됐습니다. 모든 기기에서 동일한 QR을 계속 표시합니다.'}


@app.post('/api/admin/location')
def location_ping(payload: GeoPayload, req: Request):
    user = require_login(req, 'admin')
    coords_valid(payload.lat, payload.lon, payload.accuracy)
    current = now()
    with db() as con:
        row = station_for_today(con)
        if not row or not row['active'] or row['session_id'] != user['sid']:
            raise HTTPException(409, '이 기기는 활성 QR 표시 기기가 아닙니다. 먼저 시작해 주세요.')
        con.execute('''UPDATE stations SET lat=?,lon=?,gps_accuracy_m=?,updated_at=?
                       WHERE attendance_date=?''',
                    (payload.lat, payload.lon, payload.accuracy, current.timestamp(), current.date().isoformat()))
    return {'ok': True}


@app.post('/api/admin/stop')
def stop_station(req: Request):
    user = require_login(req, 'admin')
    with db() as con:
        con.execute('UPDATE stations SET active=0 WHERE attendance_date=? AND session_id=?',
                    (now().date().isoformat(), user['sid']))
    return {'ok': True}


@app.get('/api/admin/qr.png')
def qr_image(req: Request):
    user = require_login(req, 'admin')
    current = now()
    if not qr_window_open(current):
        raise HTTPException(403, 'QR은 등록된 연습·경기 날짜에 언제든 표시할 수 있습니다.')
    with db() as con:
        if not is_practice_day(con, current.date().isoformat()):
            raise HTTPException(403, '오늘은 등록된 연습 일정이 없어 QR 출석을 열 수 없습니다.')
        station = station_for_today(con)
    if not station or not station_live(station, current):
        raise HTTPException(409, '메인 QR 기기의 위치가 최신이 아닙니다. 메인 기기에서 위치 갱신을 확인해 주세요.')
    # Any authenticated admin session can display the SAME station token.
    # Authorization to view never grants control of the anchor GPS.
    token = sign_qr(current.date().isoformat(), station['qr_token_id'] or station['session_id'])
    qr_url = browser_root(req) + '/scan?code=' + token
    img = qrcode.make(qr_url, box_size=10, border=3)
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    return StreamingResponse(buffer, media_type='image/png', headers={'Cache-Control': 'no-store, no-cache, must-revalidate'})


def username_ok(value: str):
    if not re.fullmatch(r'[A-Za-z0-9_.-]{2,40}', value):
        raise HTTPException(400, '아이디는 영문, 숫자, _, -, .만 사용할 수 있습니다 (2~40자).')


def add_student(con, username: str, name: str, password: str | None = None):
    username = username.strip().lower()
    name = name.strip()
    username_ok(username)
    if not name:
        raise HTTPException(400, '이름을 입력해 주세요.')
    if password is None or not password.strip():
        password = secrets.token_urlsafe(9)
    if len(password) < 8:
        raise HTTPException(400, '비밀번호는 8자 이상이어야 합니다.')
    try:
        con.execute('INSERT INTO users (username,name,role,password_hash,created_at) VALUES (?,?,?,?,?)',
                    (username, name, 'student', hash_password(password), iso_now()))
    except INTEGRITY_ERRORS:
        raise HTTPException(409, f'이미 사용 중인 아이디입니다: {username}')
    return {'username': username, 'name': name, 'password': password}


@app.post('/api/admin/students')
def create_student(payload: StudentPayload, req: Request):
    require_login(req, 'admin')
    with db() as con:
        info = add_student(con, payload.username, payload.name, payload.password)
    return info


@app.post('/api/admin/students/import')
def import_students(payload: ImportPayload, req: Request):
    require_login(req, 'admin')
    text = payload.csv_text.lstrip('\ufeff').strip()
    reader = csv.reader(io.StringIO(text))
    lines = list(reader)
    if not lines:
        raise HTTPException(400, '명단이 비어 있습니다.')
    if [h.strip().lower() for h in lines[0][:2]] == ['name', 'username']:
        lines = lines[1:]
    if len(lines) > 200:
        raise HTTPException(400, '한 번에 최대 200명까지 등록할 수 있습니다.')
    clean = []
    for i, fields in enumerate(lines, start=1):
        if not fields or all(not f.strip() for f in fields):
            continue
        if len(fields) < 2:
            raise HTTPException(400, f'{i}행에는 이름,아이디가 필요합니다.')
        name, username = fields[0].strip(), fields[1].strip().lower()
        username_ok(username)
        if not name:
            raise HTTPException(400, f'{i}행의 이름이 비어 있습니다.')
        clean.append((name, username))
    if len({x[1] for x in clean}) != len(clean):
        raise HTTPException(400, '명단에 중복 아이디가 있습니다.')
    result = []
    with db() as con:
        # Atomic: if an ID already exists, no partial import is committed.
        for name, username in clean:
            result.append(add_student(con, username, name))
    return {'created': result}


@app.post('/api/admin/students/{student_id}/reset')
def reset_student(student_id: int, req: Request):
    require_login(req, 'admin')
    pwd = secrets.token_urlsafe(10)
    with db() as con:
        updated = con.execute("UPDATE users SET password_hash=? WHERE id=? AND role='student' AND active=1",
                              (hash_password(pwd), student_id)).rowcount
        if not updated:
            raise HTTPException(404, '해당 학생을 찾을 수 없습니다.')
        row = con.execute('SELECT name,username FROM users WHERE id=?', (student_id,)).fetchone()
        con.execute('DELETE FROM sessions WHERE user_id=?', (student_id,))
    return {'name': row['name'], 'username': row['username'], 'password': pwd}



@app.delete('/api/admin/students/{student_id}')
def deactivate_student(student_id: int, req: Request):
    require_login(req, 'admin')
    with db() as con:
        updated = con.execute("UPDATE users SET active=0 WHERE id=? AND role='student' AND active=1", (student_id,)).rowcount
        if not updated:
            raise HTTPException(404, '해당 학생을 찾을 수 없습니다.')
        con.execute('DELETE FROM sessions WHERE user_id=?', (student_id,))
    return {'ok': True}


@app.post('/api/admin/attendance/manual')
def manual_attendance(payload: ManualPayload, req: Request):
    require_login(req, 'admin')
    day = date_str(payload.attendance_date)
    if day > now().date().isoformat():
        raise HTTPException(400, '미래 날짜에는 출석을 입력할 수 없습니다.')
    with db() as con:
        student = con.execute("SELECT id FROM users WHERE id=? AND active=1 AND role='student'",
                              (payload.student_id,)).fetchone()
        if not student:
            raise HTTPException(404, '학생을 찾을 수 없습니다.')
        existing = con.execute('SELECT id FROM attendance WHERE attendance_date=? AND student_id=?',
                               (day, payload.student_id)).fetchone()
        if existing:
            raise HTTPException(409, '이미 출석 기록이 있습니다.')
        con.execute('''INSERT INTO attendance (attendance_date, student_id, checked_at, method, note)
                       VALUES (?,?,?,?,?)''', (day, payload.student_id, iso_now(), 'manual', payload.note.strip()))
    return {'ok': True}




def add_attendance_audit(con, admin_id: int, day: str, student_id: int,
                         before: dict, after: dict, reason: str):
    con.execute('''INSERT INTO attendance_edits
                   (attendance_date, student_id, admin_id, previous_state, new_state, reason, edited_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (day, student_id, admin_id, json.dumps(before, ensure_ascii=False),
                 json.dumps(after, ensure_ascii=False), reason, iso_now()))


@app.patch('/api/admin/attendance/{student_id}')
def edit_attendance(student_id: int, payload: AttendanceEditPayload, req: Request):
    admin = require_login(req, 'admin')
    day = date_str(payload.attendance_date)
    if day > now().date().isoformat():
        raise HTTPException(400, '미래 출석은 수정할 수 없습니다.')
    reason = payload.reason.strip()
    if len(reason) < 2:
        raise HTTPException(400, '변경 사유를 2자 이상 입력하세요.')
    fee = payload.fee_dollars if payload.status == 'late' else 0
    if payload.status == 'late' and fee == 0:
        raise HTTPException(400, '지각 처리할 때는 지각비를 $1 이상 입력하세요.')
    with db() as con:
        student = con.execute("SELECT id FROM users WHERE id=? AND role='student' AND active=1",
                              (student_id,)).fetchone()
        if not student:
            raise HTTPException(404, '학생을 찾을 수 없습니다.')
        row = con.execute('SELECT * FROM attendance WHERE student_id=? AND attendance_date=?',
                          (student_id, day)).fetchone()
        before = dict(row) if row else {}
        if row and row['fee_paid'] and (fee != row['fee_dollars'] or payload.status in ('absent', 'excused')):
            raise HTTPException(409, '수납 완료된 지각비가 있습니다. 수납 체크를 해제한 뒤 출석을 수정하세요.')
        excused = con.execute('SELECT kind FROM exemptions WHERE waived=1 AND student_id=? AND practice_date=?',
                              (student_id, day)).fetchone()
        if fee and excused:
            raise HTTPException(409, '정오 이전 면제 신청이 있으므로 지각비를 청구할 수 없습니다.')
        if payload.status == 'absent':
            if not row:
                raise HTTPException(404, '삭제할 출석 기록이 없습니다. 이미 미출석 상태입니다.')
            con.execute('DELETE FROM attendance WHERE id=?', (row['id'],))
            after = {'status':'absent', 'fee_dollars':0}
        else:
            admin_excused = int(payload.status == 'excused')
            if row:
                con.execute('''UPDATE attendance SET fee_dollars=?,admin_excused=?,
                               note=? WHERE id=?''',
                            (fee, admin_excused, reason, row['id']))
            else:
                con.execute('''INSERT INTO attendance
                               (attendance_date,student_id,checked_at,method,note,fee_dollars,admin_excused)
                               VALUES (?,?,?,?,?,?,?)''',
                            (day, student_id, iso_now(), 'manual', reason, fee, admin_excused))
            after = {'status':payload.status,'fee_dollars':fee,'admin_excused':admin_excused,'note':reason}
        add_attendance_audit(con, admin['id'], day, student_id, before, after, reason)
    return {'ok':True, 'status':payload.status, 'fee_dollars':fee}


@app.post('/api/admin/attendance/payment')
def set_fine_payment(payload: FinePaymentPayload, req: Request):
    admin = require_login(req, 'admin')
    day = date_str(payload.attendance_date)
    with db() as con:
        row = con.execute('''SELECT * FROM attendance WHERE attendance_date=? AND student_id=?''',
                          (day, payload.student_id)).fetchone()
        if not row:
            raise HTTPException(404, '출석 기록을 찾을 수 없습니다.')
        if payload.paid and (row['fee_dollars'] <= 0 or row['admin_excused']):
            raise HTTPException(409, '청구 지각비가 있는 경우에만 수납 처리할 수 있습니다.')
        if bool(row['fee_paid']) == payload.paid:
            return {'ok':True, 'paid':payload.paid}
        con.execute('UPDATE attendance SET fee_paid=?,fee_paid_at=? WHERE id=?',
                    (int(payload.paid), iso_now() if payload.paid else None, row['id']))
        add_attendance_audit(con, admin['id'], day, payload.student_id,
                             {'fee_paid':bool(row['fee_paid']), 'fee_dollars':row['fee_dollars']},
                             {'fee_paid':payload.paid, 'fee_dollars':row['fee_dollars']},
                             '지각비 수납 확인' if payload.paid else '지각비 수납 취소')
    return {'ok':True, 'paid':payload.paid}


@app.get('/api/admin/attendance/edits')
def list_attendance_edits(req: Request):
    require_login(req, 'admin')
    with db() as con:
        rows = con.execute('''SELECT e.attendance_date,e.edited_at,e.reason,u.name
                              FROM attendance_edits e JOIN users u ON u.id=e.student_id
                              ORDER BY e.id DESC LIMIT 50''').fetchall()
    return [dict(r) for r in rows]


def budget_totals(con):
    fine = con.execute('''SELECT
        COALESCE(SUM(CASE WHEN fee_paid=1 THEN fee_dollars ELSE 0 END),0) AS paid,
        COALESCE(SUM(CASE WHEN fee_paid=0 THEN fee_dollars ELSE 0 END),0) AS unpaid
        FROM attendance''').fetchone()
    amounts = con.execute('''SELECT
        COALESCE(SUM(CASE WHEN kind='income' THEN amount_cents ELSE 0 END),0) AS income,
        COALESCE(SUM(CASE WHEN kind='expense' THEN amount_cents ELSE 0 END),0) AS expense
        FROM budget_entries WHERE voided_at IS NULL''').fetchone()
    income_cents = amounts['income'] + fine['paid'] * 100
    return dict(income_cents=income_cents, expense_cents=amounts['expense'],
                balance_cents=income_cents - amounts['expense'],
                fine_received_cents=fine['paid']*100, fine_unpaid_cents=fine['unpaid']*100,
                other_income_cents=amounts['income'])


@app.get('/api/admin/budget')
def get_budget(req: Request):
    require_login(req, 'admin')
    with db() as con:
        summary = budget_totals(con)
        entries = con.execute('''SELECT id,entry_date,kind,category,amount_cents,note,created_at
                                 FROM budget_entries WHERE voided_at IS NULL
                                 ORDER BY entry_date DESC,id DESC LIMIT 250''').fetchall()
        fines = con.execute('''SELECT a.attendance_date, a.fee_dollars, a.fee_paid_at, u.name
                               FROM attendance a JOIN users u ON a.student_id=u.id
                               WHERE a.fee_paid=1 ORDER BY a.fee_paid_at DESC LIMIT 250''').fetchall()
    return {'summary':summary,'entries':[dict(x) for x in entries],
            'paid_fines':[dict(x) for x in fines]}


@app.post('/api/admin/budget/entries')
def create_budget_entry(payload: BudgetEntryPayload, req: Request):
    admin = require_login(req,'admin')
    day = date_str(payload.entry_date)
    category = payload.category.strip()
    if not category:
        raise HTTPException(400, '분류를 입력하세요.')
    with db() as con:
        con.execute('''INSERT INTO budget_entries
                       (entry_date,kind,category,amount_cents,note,created_at,created_by)
                       VALUES (?,?,?,?,?,?,?)''',
                    (day,payload.kind,category,payload.amount_cents,payload.note.strip(),iso_now(),admin['id']))
    return {'ok':True}


@app.delete('/api/admin/budget/entries/{entry_id}')
def void_budget_entry(entry_id: int, req: Request):
    require_login(req,'admin')
    with db() as con:
        count = con.execute('UPDATE budget_entries SET voided_at=? WHERE id=? AND voided_at IS NULL',
                            (iso_now(),entry_id)).rowcount
        if not count:
            raise HTTPException(404, '해당 예산 내역이 없습니다.')
    return {'ok':True}


@app.get('/api/admin/budget/export.csv')
def budget_csv(req: Request):
    require_login(req,'admin')
    with db() as con:
        entries = con.execute('''SELECT entry_date,kind,category,amount_cents,note
                                 FROM budget_entries WHERE voided_at IS NULL ORDER BY entry_date DESC''').fetchall()
        fines = con.execute('''SELECT a.attendance_date,a.fee_dollars,u.name
                               FROM attendance a JOIN users u ON u.id=a.student_id WHERE a.fee_paid=1''').fetchall()
    buffer=io.StringIO()
    writer=csv.writer(buffer)
    writer.writerow(['Date','Type','Category','Amount (USD)','Note'])
    for entry in entries:
        writer.writerow([entry['entry_date'],entry['kind'],entry['category'],
                         f"{entry['amount_cents']/100:.2f}",entry['note']])
    for fine in fines:
        writer.writerow([fine['attendance_date'],'income','지각비',
                         f"{fine['fee_dollars']:.2f}",fine['name']])
    return Response(content='\ufeff'+buffer.getvalue(),media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':'attachment; filename="bukb-budget.csv"',
                             'Cache-Control':'no-store'})


@app.get('/api/admin/export.csv')
def export_csv(req: Request, date: str | None = None):
    require_login(req, 'admin')
    day = date_str(date)
    with db() as con:
        rows = con.execute('''SELECT u.name,u.username,a.checked_at,a.method,a.distance_m,a.note,
                              a.fee_dollars,a.fee_paid,a.admin_excused,e.kind AS exemption_kind,e.reason AS exemption_reason,
                              e.requested_at AS exemption_requested_at,e.waived AS exemption_waived,e.source AS exemption_source
                              FROM users u LEFT JOIN attendance a ON a.student_id=u.id AND a.attendance_date=?
                              LEFT JOIN exemptions e ON e.student_id=u.id AND e.practice_date=?
                              WHERE u.role='student' AND u.active=1 ORDER BY u.name COLLATE NOCASE''', (day,day)).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(['Name', 'Username', 'Date', 'Status', 'Checked at', 'Late Fee (USD)', 'Fine Received', 'Method', 'Distance (m)', 'Note', 'Exemption Type', 'Notified At', 'Exemption Reason'])
    for r in rows:
        if (r['exemption_kind'] and r['exemption_waived']) or r['admin_excused']:
            status = ('Present (excused)' if r['checked_at'] else
                      ('Excused absence' if r['exemption_kind']=='absence' else 'Absent (late fee waived; no check-in)'))
        else:
            status = 'Present' if r['checked_at'] else 'Absent'
            if r['exemption_kind'] and r['exemption_waived']==0:
                status += ' (late notice, not excused)'
        writer.writerow([r['name'], r['username'], day, status,
                         r['checked_at'] or '', r['fee_dollars'] or 0, 'Yes' if r['fee_paid'] else 'No', r['method'] or '',
                         r['distance_m'] if r['distance_m'] is not None else '', r['note'] or '',
                         r['exemption_kind'] or '', r['exemption_requested_at'] or '', r['exemption_reason'] or ''])
    content = '\ufeff' + buffer.getvalue()  # UTF-8 BOM keeps Korean names intact in Excel.
    return Response(content=content, media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="courtcheck-{day}.csv"',
                             'Cache-Control': 'no-store'})


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    return JSONResponse({'detail': exc.detail}, status_code=exc.status_code)


class PasswordChangePayload(BaseModel):
    old_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


@app.post('/api/me/password')
def change_password(payload: PasswordChangePayload, req: Request):
    user = require_login(req)
    with db() as con:
        row = con.execute('SELECT password_hash FROM users WHERE id=?', (user['id'],)).fetchone()
        if not row or not verify_password(payload.old_password, row['password_hash']):
            raise HTTPException(403, '현재 비밀번호가 틀렸습니다.')
        con.execute('UPDATE users SET password_hash=? WHERE id=?',
                    (hash_password(payload.new_password), user['id']))
        con.execute('DELETE FROM sessions WHERE user_id=? AND id!=?', (user['id'], user['sid']))
    return {'ok': True}
, max_length=5)
    event_kind: Literal['practice', 'game'] = 'practice'


class ExemptionPayload(BaseModel):
    practice_date: str
    kind: Literal['absence', 'late']
    reason: str = Field(default='', max_length=250)


class AdminNoticePayload(ExemptionPayload):
    student_id: int
    waived: bool


def is_practice_day(con, day: str) -> bool:
    return bool(con.execute('SELECT 1 FROM practices WHERE practice_date=?', (day,)).fetchone())


def exemption_open(practice_day: str, current: datetime | None = None) -> bool:
    """Accept notice up to two weeks ahead, until noon on practice day (Boston time)."""
    current = current or now()
    practice_date = date.fromisoformat(practice_day)
    days_until = (practice_date - current.date()).days
    deadline = datetime.combine(practice_date, EXEMPTION_DEADLINE, TZ)
    return 0 <= days_until <= EXEMPTION_ADVANCE_DAYS and current <= deadline


def exemption_record(con, student_id: int, day: str):
    return con.execute('SELECT kind,reason,requested_at,source FROM exemptions WHERE practice_date=? AND student_id=? AND waived=1',
                       (day, student_id)).fetchone()


LOGIN_FAILS: dict[str, list[float]] = {}


@app.get('/')
def homepage():
    return FileResponse(STATIC / 'index.html')


@app.get('/admin')
def admin_page():
    return FileResponse(STATIC / 'admin.html')


@app.get('/student')
def student_page():
    return FileResponse(STATIC / 'student.html')


@app.get('/scan')
def scan_page():
    return FileResponse(STATIC / 'scan.html')


@app.get('/static/{filename}')
def static_file(filename: str):
    if filename not in {'style.css', 'app.js', 'bukb-logo.svg', 'bukb-logo.png'}:
        raise HTTPException(404, '파일을 찾을 수 없습니다.')
    path = STATIC / filename
    if not path.is_file():
        raise HTTPException(404, '파일을 찾을 수 없습니다.')
    return FileResponse(path)


@app.get('/api/public/config')
def config():
    current = now()
    a, b = window_bounds(current.date())
    with db() as con:
        scheduled = is_practice_day(con, current.date().isoformat())
        station = station_for_today(con) if scheduled else None
    return dict(now=current.isoformat(timespec='seconds'), time_zone=TIME_ZONE_NAME,
                start=START, grace_end=GRACE_END, end=END, open=scheduled and qr_window_open(current),
                practice_today=scheduled, opens_at=(a-timedelta(hours=1)).isoformat(), closes_at=b.isoformat(),
                interval_minutes=FEE_INTERVAL_MINUTES, fee_per_interval=FEE_PER_INTERVAL,
                current_fee=late_fee(current,station['started_at']) if station else 0, exemption_deadline='12:00',
                exemption_advance_days=EXEMPTION_ADVANCE_DAYS, distance_limit_m=DIST_LIMIT,
                max_accuracy_m=GPS_LIMIT)


@app.post('/api/login')
def login(payload: LoginPayload, req: Request):
    ip = req.client.host if req.client else 'unknown'
    recent = [t for t in LOGIN_FAILS.get(ip, []) if time.monotonic()-t < 600]
    LOGIN_FAILS[ip] = recent
    if len(recent) >= 8:
        raise HTTPException(429, '로그인 시도가 너무 많습니다. 잠시 후 다시 시도하세요.')
    username = payload.username.strip().lower()
    new_device_cookie = None
    with db() as con:
        user = con.execute('SELECT * FROM users WHERE username=? AND active=1', (username,)).fetchone()
        if not user or not verify_password(payload.password, user['password_hash']):
            LOGIN_FAILS[ip].append(time.monotonic())
            raise HTTPException(401, '아이디 또는 비밀번호가 올바르지 않습니다.')
        # A student may sign in from any browser. Anonymous browser ID is used
        # only to prevent multiple different student check-ins on one calendar day.
        if user['role'] == 'student':
            _, new_device_cookie = identify_device(req)
        LOGIN_FAILS.pop(ip, None)
        raw = secrets.token_urlsafe(36)
        sid = secrets.token_hex(16)
        expiry = (now()+timedelta(days=SESSION_DAYS)).isoformat(timespec='seconds')
        con.execute('INSERT INTO sessions (id, token_hash, user_id, expires_at) VALUES (?,?,?,?)',
                    (sid, hashlib.sha256(raw.encode()).hexdigest(), user['id'], expiry))
    resp = JSONResponse(dict(ok=True, user=dict(id=user['id'], name=user['name'], username=user['username'], role=user['role'])))
    secure = os.getenv('COOKIE_SECURE', '').lower() == 'true' or req.url.scheme == 'https'
    resp.set_cookie(COOKIE_NAME, raw, httponly=True, secure=secure, samesite='lax',
                    max_age=SESSION_DAYS*86400, path='/')
    if new_device_cookie:
        resp.set_cookie(DEVICE_COOKIE, new_device_cookie, httponly=True, secure=secure,
                        samesite='lax', max_age=DEVICE_COOKIE_DAYS*86400, path='/')
    return resp

@app.post('/api/logout')
def logout(req: Request):
    token = req.cookies.get(COOKIE_NAME)
    if token:
        with db() as con:
            con.execute('DELETE FROM sessions WHERE token_hash=?', (hashlib.sha256(token.encode()).hexdigest(),))
    resp = JSONResponse({'ok': True})
    resp.delete_cookie(COOKIE_NAME, path='/')
    # Keep the browser token to reject a different student's check-in on the same day.
    return resp


@app.get('/api/me')
def me(req: Request):
    user = require_login(req)
    return dict(id=user['id'], name=user['name'], username=user['username'], role=user['role'])


@app.get('/api/student/status')
def student_status(req: Request):
    user = require_login(req, 'student')
    today = now().date().isoformat()
    with db() as con:
        row = con.execute('SELECT * FROM attendance WHERE student_id=? AND attendance_date=?',
                          (user['id'], today)).fetchone()
        exemption = exemption_record(con, user['id'], today)
    result = config()
    if exemption and not row:
        result['current_fee'] = 0
    return dict(checkin=dict(row) if row else None,
                exemption=dict(exemption) if exemption else None, **result)


@app.get('/api/student/practices')
def student_practices(req: Request):
    user = require_login(req, 'student')
    today = now().date().isoformat()
    with db() as con:
        rows = con.execute('''SELECT p.practice_date, p.location,
                                    e.kind AS exemption_kind, e.reason AS exemption_reason,
                                    e.requested_at AS exemption_requested_at,
                                    e.waived AS exemption_waived, e.source AS exemption_source,
                                    a.checked_at, a.fee_dollars
                              FROM practices p
                              LEFT JOIN exemptions e ON e.practice_date=p.practice_date AND e.student_id=?
                              LEFT JOIN attendance a ON a.attendance_date=p.practice_date AND a.student_id=?
                              WHERE p.practice_date>=? ORDER BY p.practice_date LIMIT 120''',
                           (user['id'], user['id'], today)).fetchall()
    return [{**dict(r), 'can_request': exemption_open(r['practice_date']),
             'request_too_early': (date.fromisoformat(r['practice_date'])-now().date()).days > EXEMPTION_ADVANCE_DAYS}
            for r in rows]


@app.get('/api/student/exemptions')
def student_exemptions(req: Request):
    user = require_login(req, 'student')
    with db() as con:
        rows = con.execute('''SELECT e.practice_date,e.kind,e.reason,e.requested_at,e.waived,e.source,p.location,
                                    a.checked_at, a.fee_dollars
                              FROM exemptions e JOIN practices p ON e.practice_date=p.practice_date
                              LEFT JOIN attendance a ON a.attendance_date=e.practice_date AND a.student_id=e.student_id
                              WHERE e.student_id=? ORDER BY e.practice_date DESC LIMIT 100''',
                           (user['id'],)).fetchall()
    return [dict(r) for r in rows]


@app.post('/api/student/exemptions')
def submit_exemption(payload: ExemptionPayload, req: Request):
    user = require_login(req, 'student')
    day = date_str(payload.practice_date)
    current = now()  # Deadline always uses server time in Boston, not browser time.
    if not exemption_open(day, current):
        raise HTTPException(403, '면제 신청은 연습일 2주 전부터 당일 오후 12:00까지만 가능합니다.')
    with db() as con:
        practice = con.execute('SELECT practice_date FROM practices WHERE practice_date=?', (day,)).fetchone()
        if not practice:
            raise HTTPException(404, '등록된 연습 일정이 아닙니다. 관리자에게 확인해 주세요.')
        existing = con.execute('SELECT id FROM attendance WHERE attendance_date=? AND student_id=?',
                               (day, user['id'])).fetchone()
        if existing:
            raise HTTPException(409, '이미 출석한 날짜에는 면제 신청을 변경할 수 없습니다.')
        existing_notice = con.execute('SELECT source FROM exemptions WHERE practice_date=? AND student_id=?', (day, user['id'])).fetchone()
        if existing_notice and existing_notice['source']=='admin':
            raise HTTPException(409, '관리자가 대신 등록한 연락 내역입니다. 변경은 관리자에게 요청해 주세요.')
        con.execute('''INSERT INTO exemptions (practice_date,student_id,kind,reason,requested_at)
                       VALUES (?,?,?,?,?) ON CONFLICT (practice_date,student_id)
                       DO UPDATE SET kind=excluded.kind,reason=excluded.reason,requested_at=excluded.requested_at''',
                    (day, user['id'], payload.kind, payload.reason.strip(), current.isoformat(timespec='seconds')))
    return {'ok': True, 'auto_approved': True, 'kind': payload.kind, 'practice_date': day,
            'requested_at': current.isoformat(timespec='seconds')}


@app.delete('/api/student/exemptions/{practice_date}')
def cancel_exemption(practice_date: str, req: Request):
    user = require_login(req, 'student')
    day = date_str(practice_date)
    if not exemption_open(day):
        raise HTTPException(403, '면제 신청은 연습일 2주 전부터 당일 오후 12:00까지만 변경·취소할 수 있습니다.')
    with db() as con:
        removed = con.execute("DELETE FROM exemptions WHERE practice_date=? AND student_id=? AND source='student'",
                              (day, user['id'])).rowcount
        if not removed:
            raise HTTPException(404, '취소할 면제 신청이 없습니다.')
    return {'ok': True}


@app.get('/api/student/history')
def student_history(req: Request):
    user = require_login(req, 'student')
    with db() as con:
        rows = con.execute('''SELECT attendance_date, checked_at, method, distance_m, fee_dollars, admin_excused, fee_paid
                              FROM attendance WHERE student_id=? ORDER BY attendance_date DESC LIMIT 30''',
                           (user['id'],)).fetchall()
    return [dict(x) for x in rows]


@app.post('/api/checkin')
def checkin(payload: CheckinPayload, req: Request):
    user = require_login(req, 'student')
    current = now()  # Fees use SERVER time, never time supplied by the browser.
    if not qr_window_open(current):
        raise HTTPException(403, 'QR 출석은 연습 시작 1시간 전(오후 5시)부터 가능합니다.')
    device_digest = browser_device_hash(req)
    coords_valid(payload.lat, payload.lon, payload.accuracy)
    with db() as con:
        if not is_practice_day(con, current.date().isoformat()):
            raise HTTPException(403, '오늘은 등록된 연습 일정이 없어 QR 출석과 지각비가 발생하지 않습니다.')
        existing = con.execute('SELECT * FROM attendance WHERE student_id=? AND attendance_date=?',
                               (user['id'], current.date().isoformat())).fetchone()
        if existing:
            return {'ok': True, 'duplicate': True, 'checked_at': existing['checked_at'],
                    'fee_dollars': existing['fee_dollars']}
        other = con.execute('''SELECT student_id FROM attendance
                               WHERE attendance_date=? AND device_hash=?''',
                            (current.date().isoformat(), device_digest)).fetchone()
        if other:
            raise HTTPException(409, '이 브라우저에서는 오늘 이미 다른 계정으로 출석했습니다. 본인 기기로 출석해 주세요.')
        station = station_for_today(con)
        if not station or not station_live(station, current):
            raise HTTPException(409, '관리자의 QR 표시 기기 위치가 최신이 아닙니다. 관리자에게 알려주세요.')
        verify_qr(payload.token, current, station['qr_token_id'] or station['session_id'])
        dist = haversine(station['lat'], station['lon'], payload.lat, payload.lon)
        if dist > DIST_LIMIT:
            raise HTTPException(403, f'QR 표시 기기에서 약 {dist:.1f}m 떨어진 것으로 확인되었습니다. {DIST_LIMIT:g}m 이내에서 다시 시도하세요.')
        exemption = exemption_record(con, user['id'], current.date().isoformat())
        fee = 0 if exemption else late_fee(current, station['started_at'])
        try:
            con.execute('''INSERT INTO attendance
                           (attendance_date,student_id,checked_at,method,distance_m,accuracy_m,fee_dollars,device_hash)
                           VALUES (?,?,?,?,?,?,?,?)''',
                        (current.date().isoformat(), user['id'], current.isoformat(timespec='seconds'),
                         'qr', round(dist, 2), payload.accuracy, fee, device_digest))
        except INTEGRITY_ERRORS:
            # Unique indexes protect against concurrent submissions as well.
            raise HTTPException(409, '오늘 이미 출석했거나 이 브라우저에서 다른 학생이 출석했습니다.')
    return {'ok': True, 'duplicate': False, 'distance_m': round(dist, 1),
            'checked_at': current.isoformat(timespec='seconds'), 'fee_dollars': fee}


@app.get('/api/admin/overview')
def admin_overview(req: Request, date: str | None = None):
    user = require_login(req, 'admin')
    d = date_str(date)
    current = now()
    with db() as con:
        roster = con.execute('''SELECT u.id, u.name, u.username, a.checked_at, a.method,
                                  a.distance_m, a.note, a.fee_dollars,
                                  a.fee_paid, a.fee_paid_at, a.admin_excused,
                                  e.kind AS exemption_kind, e.reason AS exemption_reason,
                                  e.requested_at AS exemption_requested_at,
                                  e.waived AS exemption_waived, e.source AS exemption_source
                                  FROM users u LEFT JOIN attendance a
                                  ON a.student_id=u.id AND a.attendance_date=?
                                  LEFT JOIN exemptions e ON e.student_id=u.id AND e.practice_date=?
                                  WHERE u.role='student' AND u.active=1 ORDER BY u.name COLLATE NOCASE''', (d,d)).fetchall()
        station = station_for_today(con)
        selected_practice = is_practice_day(con, d)
        today_practice = is_practice_day(con, current.date().isoformat())
    station_owner = bool(station and station['session_id'] == user['sid'])
    live = station_live(station, current)
    students = [dict(r) for r in roster]
    return dict(date=d, today=current.date().isoformat(), now=current.isoformat(timespec='seconds'),
                open=today_practice and qr_window_open(current), practice_today=today_practice,
                selected_practice=selected_practice, start=START, grace_end=GRACE_END, end=END,
                interval_minutes=FEE_INTERVAL_MINUTES, fee_per_interval=FEE_PER_INTERVAL,
                station_active=bool(station and station['active']), station_owner=station_owner,
                station_live=live, station_accuracy_m=station['gps_accuracy_m'] if station and live else None,
                station_age_s=round(current.timestamp()-station['updated_at']) if station and station['updated_at'] else None,
                qr_available=today_practice and qr_window_open(current) and live,
                qr_version=(hashlib.sha256(((station['qr_token_id'] or station['session_id'])+current.date().isoformat()).encode()).hexdigest()[:12] if station else None),
                students=students,
                total=len(students), present=sum(1 for r in students if r['checked_at']),
                excused=sum(1 for r in students if (r['exemption_kind'] and r['exemption_waived']) or r['admin_excused']),
                unexcused_absent=sum(1 for r in students if not r['checked_at'] and not (r['exemption_kind']=='absence' and r['exemption_waived'])) if selected_practice else 0,
                total_fees=sum(r['fee_dollars'] or 0 for r in students),
                fees_paid=sum((r['fee_dollars'] or 0) for r in students if r['fee_paid']),
                fees_unpaid=sum((r['fee_dollars'] or 0) for r in students if not r['fee_paid']))


@app.get('/api/admin/practices')
def admin_practices(req: Request):
    require_login(req, 'admin')
    with db() as con:
        rows = con.execute('''SELECT p.practice_date,p.location,
                                    (SELECT COUNT(*) FROM exemptions e WHERE e.practice_date=p.practice_date) AS notice_count
                              FROM practices p ORDER BY p.practice_date DESC LIMIT 200''').fetchall()
    return [dict(r) for r in rows]


@app.post('/api/admin/practices')
def save_practice(payload: PracticePayload, req: Request):
    require_login(req, 'admin')
    day = date_str(payload.practice_date)
    with db() as con:
        con.execute('''INSERT INTO practices(practice_date,location,created_at) VALUES(?,?,?)
                       ON CONFLICT (practice_date) DO UPDATE SET location=excluded.location''',
                    (day, payload.location.strip(), iso_now()))
    return {'ok': True, 'practice_date': day}


@app.delete('/api/admin/practices/{practice_date}')
def remove_practice(practice_date: str, req: Request):
    require_login(req, 'admin')
    day = date_str(practice_date)
    with db() as con:
        requested = con.execute('SELECT COUNT(*) FROM exemptions WHERE practice_date=?', (day,)).fetchone()[0]
        if requested:
            raise HTTPException(409, '면제 신청이 있는 일정은 삭제할 수 없습니다. 관리자에게 별도 문의해 주세요.')
        existing = con.execute('SELECT COUNT(*) FROM attendance WHERE attendance_date=?', (day,)).fetchone()[0]
        if existing:
            raise HTTPException(409, '출석 기록이 있는 일정은 삭제할 수 없습니다.')
        removed = con.execute('DELETE FROM practices WHERE practice_date=?', (day,)).rowcount
        if not removed:
            raise HTTPException(404, '해당 연습 일정이 없습니다.')
    return {'ok': True}


@app.get('/api/admin/exemptions')
def admin_exemptions(req: Request):
    require_login(req, 'admin')
    with db() as con:
        rows = con.execute('''SELECT e.practice_date,e.kind,e.reason,e.requested_at,e.waived,e.source,e.student_id,
                                    u.name,u.username,p.location,a.checked_at,a.fee_dollars
                              FROM exemptions e JOIN users u ON u.id=e.student_id
                              JOIN practices p ON p.practice_date=e.practice_date
                              LEFT JOIN attendance a ON a.attendance_date=e.practice_date AND a.student_id=e.student_id
                              WHERE u.active=1 ORDER BY e.practice_date DESC,e.requested_at DESC LIMIT 500''').fetchall()
    return [dict(r) for r in rows]


@app.post('/api/admin/exemptions/manual')
def admin_record_notice(payload: AdminNoticePayload, req: Request):
    admin = require_login(req, 'admin')
    day = date_str(payload.practice_date)
    with db() as con:
        if not is_practice_day(con, day):
            raise HTTPException(404, '등록된 연습 일정만 선택할 수 있습니다.')
        student = con.execute("SELECT id FROM users WHERE id=? AND role='student' AND active=1",
                              (payload.student_id,)).fetchone()
        if not student:
            raise HTTPException(404, '학생을 찾을 수 없습니다.')
        existing = con.execute('SELECT kind,reason,waived,source FROM exemptions WHERE practice_date=? AND student_id=?',
                               (day, payload.student_id)).fetchone()
        attendance = con.execute('SELECT * FROM attendance WHERE attendance_date=? AND student_id=?',
                                 (day, payload.student_id)).fetchone()
        if payload.waived and attendance and attendance['fee_paid'] and attendance['fee_dollars'] > 0:
            raise HTTPException(409, '이미 수납된 지각비가 있습니다. 먼저 수납 체크를 해제해 주세요.')
        if existing and existing['source']=='student' and not payload.waived:
            raise HTTPException(409, '학생이 기한 내 직접 신청한 면제는 기한 후 연락으로 덮어쓸 수 없습니다.')
        con.execute('''INSERT INTO exemptions(practice_date,student_id,kind,reason,requested_at,waived,source)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(practice_date,student_id)
                       DO UPDATE SET kind=excluded.kind,reason=excluded.reason,requested_at=excluded.requested_at,
                                     waived=excluded.waived,source=excluded.source''',
                    (day,payload.student_id,payload.kind,payload.reason.strip(),iso_now(),int(payload.waived),'admin'))
        if payload.waived and attendance and attendance['fee_dollars']:
            con.execute('UPDATE attendance SET fee_dollars=0 WHERE id=?', (attendance['id'],))
        add_attendance_audit(con,admin['id'],day,payload.student_id,
                             dict(existing) if existing else {},
                             {'kind':payload.kind,'waived':payload.waived,'source':'admin'},
                             '관리자 사전 연락 등록 / '+('면제' if payload.waived else '기한 후 연락'))
    return {'ok':True,'waived':payload.waived,'kind':payload.kind,'practice_date':day}


@app.post('/api/admin/start')
def start_station(payload: GeoPayload, req: Request):
    user = require_login(req, 'admin')
    coords_valid(payload.lat, payload.lon, payload.accuracy)
    current = now()
    _, closing = window_bounds(current.date())
    if not qr_window_open(current):
        raise HTTPException(403, 'QR은 연습 시작 1시간 전(오후 5시)부터 열 수 있습니다.')
    with db() as con:
        if not is_practice_day(con, current.date().isoformat()):
            raise HTTPException(403, '오늘은 등록된 연습 일정이 없습니다. 먼저 연습 일정을 등록해 주세요.')
        # Each device pressing QR Start becomes the latest GPS anchor.
        # The QR token ID and original start time remain unchanged all day.
        con.execute('''INSERT INTO stations
                       (attendance_date,session_id,qr_token_id,active,lat,lon,gps_accuracy_m,updated_at,started_at)
                       VALUES (?,?,?,?,?,?,?,?,?)
                       ON CONFLICT(attendance_date) DO UPDATE SET
                       session_id=excluded.session_id, active=1,
                       lat=excluded.lat, lon=excluded.lon, gps_accuracy_m=excluded.gps_accuracy_m,
                       updated_at=excluded.updated_at, started_at=stations.started_at''',
                    (current.date().isoformat(), user['sid'], secrets.token_hex(16), 1,
                     payload.lat, payload.lon, payload.accuracy,
                     current.timestamp(), current.isoformat(timespec='seconds')))
    return {'ok': True, 'mode': 'owner',
            'message': '이 기기가 최신 QR 위치 기준으로 설정됐습니다. 모든 기기에서 동일한 QR을 계속 표시합니다.'}


@app.post('/api/admin/location')
def location_ping(payload: GeoPayload, req: Request):
    user = require_login(req, 'admin')
    coords_valid(payload.lat, payload.lon, payload.accuracy)
    current = now()
    with db() as con:
        row = station_for_today(con)
        if not row or not row['active'] or row['session_id'] != user['sid']:
            raise HTTPException(409, '이 기기는 활성 QR 표시 기기가 아닙니다. 먼저 시작해 주세요.')
        con.execute('''UPDATE stations SET lat=?,lon=?,gps_accuracy_m=?,updated_at=?
                       WHERE attendance_date=?''',
                    (payload.lat, payload.lon, payload.accuracy, current.timestamp(), current.date().isoformat()))
    return {'ok': True}


@app.post('/api/admin/stop')
def stop_station(req: Request):
    user = require_login(req, 'admin')
    with db() as con:
        con.execute('UPDATE stations SET active=0 WHERE attendance_date=? AND session_id=?',
                    (now().date().isoformat(), user['sid']))
    return {'ok': True}


@app.get('/api/admin/qr.png')
def qr_image(req: Request):
    user = require_login(req, 'admin')
    current = now()
    if not qr_window_open(current):
        raise HTTPException(403, 'QR은 연습 시작 1시간 전(오후 5시)부터 표시할 수 있습니다.')
    with db() as con:
        if not is_practice_day(con, current.date().isoformat()):
            raise HTTPException(403, '오늘은 등록된 연습 일정이 없어 QR 출석을 열 수 없습니다.')
        station = station_for_today(con)
    if not station or not station_live(station, current):
        raise HTTPException(409, '메인 QR 기기의 위치가 최신이 아닙니다. 메인 기기에서 위치 갱신을 확인해 주세요.')
    # Any authenticated admin session can display the SAME station token.
    # Authorization to view never grants control of the anchor GPS.
    token = sign_qr(current.date().isoformat(), station['qr_token_id'] or station['session_id'])
    qr_url = browser_root(req) + '/scan?code=' + token
    img = qrcode.make(qr_url, box_size=10, border=3)
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    buffer.seek(0)
    return StreamingResponse(buffer, media_type='image/png', headers={'Cache-Control': 'no-store, no-cache, must-revalidate'})


def username_ok(value: str):
    if not re.fullmatch(r'[A-Za-z0-9_.-]{2,40}', value):
        raise HTTPException(400, '아이디는 영문, 숫자, _, -, .만 사용할 수 있습니다 (2~40자).')


def add_student(con, username: str, name: str, password: str | None = None):
    username = username.strip().lower()
    name = name.strip()
    username_ok(username)
    if not name:
        raise HTTPException(400, '이름을 입력해 주세요.')
    if password is None or not password.strip():
        password = secrets.token_urlsafe(9)
    if len(password) < 8:
        raise HTTPException(400, '비밀번호는 8자 이상이어야 합니다.')
    try:
        con.execute('INSERT INTO users (username,name,role,password_hash,created_at) VALUES (?,?,?,?,?)',
                    (username, name, 'student', hash_password(password), iso_now()))
    except INTEGRITY_ERRORS:
        raise HTTPException(409, f'이미 사용 중인 아이디입니다: {username}')
    return {'username': username, 'name': name, 'password': password}


@app.post('/api/admin/students')
def create_student(payload: StudentPayload, req: Request):
    require_login(req, 'admin')
    with db() as con:
        info = add_student(con, payload.username, payload.name, payload.password)
    return info


@app.post('/api/admin/students/import')
def import_students(payload: ImportPayload, req: Request):
    require_login(req, 'admin')
    text = payload.csv_text.lstrip('\ufeff').strip()
    reader = csv.reader(io.StringIO(text))
    lines = list(reader)
    if not lines:
        raise HTTPException(400, '명단이 비어 있습니다.')
    if [h.strip().lower() for h in lines[0][:2]] == ['name', 'username']:
        lines = lines[1:]
    if len(lines) > 200:
        raise HTTPException(400, '한 번에 최대 200명까지 등록할 수 있습니다.')
    clean = []
    for i, fields in enumerate(lines, start=1):
        if not fields or all(not f.strip() for f in fields):
            continue
        if len(fields) < 2:
            raise HTTPException(400, f'{i}행에는 이름,아이디가 필요합니다.')
        name, username = fields[0].strip(), fields[1].strip().lower()
        username_ok(username)
        if not name:
            raise HTTPException(400, f'{i}행의 이름이 비어 있습니다.')
        clean.append((name, username))
    if len({x[1] for x in clean}) != len(clean):
        raise HTTPException(400, '명단에 중복 아이디가 있습니다.')
    result = []
    with db() as con:
        # Atomic: if an ID already exists, no partial import is committed.
        for name, username in clean:
            result.append(add_student(con, username, name))
    return {'created': result}


@app.post('/api/admin/students/{student_id}/reset')
def reset_student(student_id: int, req: Request):
    require_login(req, 'admin')
    pwd = secrets.token_urlsafe(10)
    with db() as con:
        updated = con.execute("UPDATE users SET password_hash=? WHERE id=? AND role='student' AND active=1",
                              (hash_password(pwd), student_id)).rowcount
        if not updated:
            raise HTTPException(404, '해당 학생을 찾을 수 없습니다.')
        row = con.execute('SELECT name,username FROM users WHERE id=?', (student_id,)).fetchone()
        con.execute('DELETE FROM sessions WHERE user_id=?', (student_id,))
    return {'name': row['name'], 'username': row['username'], 'password': pwd}



@app.delete('/api/admin/students/{student_id}')
def deactivate_student(student_id: int, req: Request):
    require_login(req, 'admin')
    with db() as con:
        updated = con.execute("UPDATE users SET active=0 WHERE id=? AND role='student' AND active=1", (student_id,)).rowcount
        if not updated:
            raise HTTPException(404, '해당 학생을 찾을 수 없습니다.')
        con.execute('DELETE FROM sessions WHERE user_id=?', (student_id,))
    return {'ok': True}


@app.post('/api/admin/attendance/manual')
def manual_attendance(payload: ManualPayload, req: Request):
    require_login(req, 'admin')
    day = date_str(payload.attendance_date)
    if day > now().date().isoformat():
        raise HTTPException(400, '미래 날짜에는 출석을 입력할 수 없습니다.')
    with db() as con:
        student = con.execute("SELECT id FROM users WHERE id=? AND active=1 AND role='student'",
                              (payload.student_id,)).fetchone()
        if not student:
            raise HTTPException(404, '학생을 찾을 수 없습니다.')
        existing = con.execute('SELECT id FROM attendance WHERE attendance_date=? AND student_id=?',
                               (day, payload.student_id)).fetchone()
        if existing:
            raise HTTPException(409, '이미 출석 기록이 있습니다.')
        con.execute('''INSERT INTO attendance (attendance_date, student_id, checked_at, method, note)
                       VALUES (?,?,?,?,?)''', (day, payload.student_id, iso_now(), 'manual', payload.note.strip()))
    return {'ok': True}




def add_attendance_audit(con, admin_id: int, day: str, student_id: int,
                         before: dict, after: dict, reason: str):
    con.execute('''INSERT INTO attendance_edits
                   (attendance_date, student_id, admin_id, previous_state, new_state, reason, edited_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)''',
                (day, student_id, admin_id, json.dumps(before, ensure_ascii=False),
                 json.dumps(after, ensure_ascii=False), reason, iso_now()))


@app.patch('/api/admin/attendance/{student_id}')
def edit_attendance(student_id: int, payload: AttendanceEditPayload, req: Request):
    admin = require_login(req, 'admin')
    day = date_str(payload.attendance_date)
    if day > now().date().isoformat():
        raise HTTPException(400, '미래 출석은 수정할 수 없습니다.')
    reason = payload.reason.strip()
    if len(reason) < 2:
        raise HTTPException(400, '변경 사유를 2자 이상 입력하세요.')
    fee = payload.fee_dollars if payload.status == 'late' else 0
    if payload.status == 'late' and fee == 0:
        raise HTTPException(400, '지각 처리할 때는 지각비를 $1 이상 입력하세요.')
    with db() as con:
        student = con.execute("SELECT id FROM users WHERE id=? AND role='student' AND active=1",
                              (student_id,)).fetchone()
        if not student:
            raise HTTPException(404, '학생을 찾을 수 없습니다.')
        row = con.execute('SELECT * FROM attendance WHERE student_id=? AND attendance_date=?',
                          (student_id, day)).fetchone()
        before = dict(row) if row else {}
        if row and row['fee_paid'] and (fee != row['fee_dollars'] or payload.status in ('absent', 'excused')):
            raise HTTPException(409, '수납 완료된 지각비가 있습니다. 수납 체크를 해제한 뒤 출석을 수정하세요.')
        excused = con.execute('SELECT kind FROM exemptions WHERE waived=1 AND student_id=? AND practice_date=?',
                              (student_id, day)).fetchone()
        if fee and excused:
            raise HTTPException(409, '정오 이전 면제 신청이 있으므로 지각비를 청구할 수 없습니다.')
        if payload.status == 'absent':
            if not row:
                raise HTTPException(404, '삭제할 출석 기록이 없습니다. 이미 미출석 상태입니다.')
            con.execute('DELETE FROM attendance WHERE id=?', (row['id'],))
            after = {'status':'absent', 'fee_dollars':0}
        else:
            admin_excused = int(payload.status == 'excused')
            if row:
                con.execute('''UPDATE attendance SET fee_dollars=?,admin_excused=?,
                               note=? WHERE id=?''',
                            (fee, admin_excused, reason, row['id']))
            else:
                con.execute('''INSERT INTO attendance
                               (attendance_date,student_id,checked_at,method,note,fee_dollars,admin_excused)
                               VALUES (?,?,?,?,?,?,?)''',
                            (day, student_id, iso_now(), 'manual', reason, fee, admin_excused))
            after = {'status':payload.status,'fee_dollars':fee,'admin_excused':admin_excused,'note':reason}
        add_attendance_audit(con, admin['id'], day, student_id, before, after, reason)
    return {'ok':True, 'status':payload.status, 'fee_dollars':fee}


@app.post('/api/admin/attendance/payment')
def set_fine_payment(payload: FinePaymentPayload, req: Request):
    admin = require_login(req, 'admin')
    day = date_str(payload.attendance_date)
    with db() as con:
        row = con.execute('''SELECT * FROM attendance WHERE attendance_date=? AND student_id=?''',
                          (day, payload.student_id)).fetchone()
        if not row:
            raise HTTPException(404, '출석 기록을 찾을 수 없습니다.')
        if payload.paid and (row['fee_dollars'] <= 0 or row['admin_excused']):
            raise HTTPException(409, '청구 지각비가 있는 경우에만 수납 처리할 수 있습니다.')
        if bool(row['fee_paid']) == payload.paid:
            return {'ok':True, 'paid':payload.paid}
        con.execute('UPDATE attendance SET fee_paid=?,fee_paid_at=? WHERE id=?',
                    (int(payload.paid), iso_now() if payload.paid else None, row['id']))
        add_attendance_audit(con, admin['id'], day, payload.student_id,
                             {'fee_paid':bool(row['fee_paid']), 'fee_dollars':row['fee_dollars']},
                             {'fee_paid':payload.paid, 'fee_dollars':row['fee_dollars']},
                             '지각비 수납 확인' if payload.paid else '지각비 수납 취소')
    return {'ok':True, 'paid':payload.paid}


@app.get('/api/admin/attendance/edits')
def list_attendance_edits(req: Request):
    require_login(req, 'admin')
    with db() as con:
        rows = con.execute('''SELECT e.attendance_date,e.edited_at,e.reason,u.name
                              FROM attendance_edits e JOIN users u ON u.id=e.student_id
                              ORDER BY e.id DESC LIMIT 50''').fetchall()
    return [dict(r) for r in rows]


def budget_totals(con):
    fine = con.execute('''SELECT
        COALESCE(SUM(CASE WHEN fee_paid=1 THEN fee_dollars ELSE 0 END),0) AS paid,
        COALESCE(SUM(CASE WHEN fee_paid=0 THEN fee_dollars ELSE 0 END),0) AS unpaid
        FROM attendance''').fetchone()
    amounts = con.execute('''SELECT
        COALESCE(SUM(CASE WHEN kind='income' THEN amount_cents ELSE 0 END),0) AS income,
        COALESCE(SUM(CASE WHEN kind='expense' THEN amount_cents ELSE 0 END),0) AS expense
        FROM budget_entries WHERE voided_at IS NULL''').fetchone()
    income_cents = amounts['income'] + fine['paid'] * 100
    return dict(income_cents=income_cents, expense_cents=amounts['expense'],
                balance_cents=income_cents - amounts['expense'],
                fine_received_cents=fine['paid']*100, fine_unpaid_cents=fine['unpaid']*100,
                other_income_cents=amounts['income'])


@app.get('/api/admin/budget')
def get_budget(req: Request):
    require_login(req, 'admin')
    with db() as con:
        summary = budget_totals(con)
        entries = con.execute('''SELECT id,entry_date,kind,category,amount_cents,note,created_at
                                 FROM budget_entries WHERE voided_at IS NULL
                                 ORDER BY entry_date DESC,id DESC LIMIT 250''').fetchall()
        fines = con.execute('''SELECT a.attendance_date, a.fee_dollars, a.fee_paid_at, u.name
                               FROM attendance a JOIN users u ON a.student_id=u.id
                               WHERE a.fee_paid=1 ORDER BY a.fee_paid_at DESC LIMIT 250''').fetchall()
    return {'summary':summary,'entries':[dict(x) for x in entries],
            'paid_fines':[dict(x) for x in fines]}


@app.post('/api/admin/budget/entries')
def create_budget_entry(payload: BudgetEntryPayload, req: Request):
    admin = require_login(req,'admin')
    day = date_str(payload.entry_date)
    category = payload.category.strip()
    if not category:
        raise HTTPException(400, '분류를 입력하세요.')
    with db() as con:
        con.execute('''INSERT INTO budget_entries
                       (entry_date,kind,category,amount_cents,note,created_at,created_by)
                       VALUES (?,?,?,?,?,?,?)''',
                    (day,payload.kind,category,payload.amount_cents,payload.note.strip(),iso_now(),admin['id']))
    return {'ok':True}


@app.delete('/api/admin/budget/entries/{entry_id}')
def void_budget_entry(entry_id: int, req: Request):
    require_login(req,'admin')
    with db() as con:
        count = con.execute('UPDATE budget_entries SET voided_at=? WHERE id=? AND voided_at IS NULL',
                            (iso_now(),entry_id)).rowcount
        if not count:
            raise HTTPException(404, '해당 예산 내역이 없습니다.')
    return {'ok':True}


@app.get('/api/admin/budget/export.csv')
def budget_csv(req: Request):
    require_login(req,'admin')
    with db() as con:
        entries = con.execute('''SELECT entry_date,kind,category,amount_cents,note
                                 FROM budget_entries WHERE voided_at IS NULL ORDER BY entry_date DESC''').fetchall()
        fines = con.execute('''SELECT a.attendance_date,a.fee_dollars,u.name
                               FROM attendance a JOIN users u ON u.id=a.student_id WHERE a.fee_paid=1''').fetchall()
    buffer=io.StringIO()
    writer=csv.writer(buffer)
    writer.writerow(['Date','Type','Category','Amount (USD)','Note'])
    for entry in entries:
        writer.writerow([entry['entry_date'],entry['kind'],entry['category'],
                         f"{entry['amount_cents']/100:.2f}",entry['note']])
    for fine in fines:
        writer.writerow([fine['attendance_date'],'income','지각비',
                         f"{fine['fee_dollars']:.2f}",fine['name']])
    return Response(content='\ufeff'+buffer.getvalue(),media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition':'attachment; filename="bukb-budget.csv"',
                             'Cache-Control':'no-store'})


@app.get('/api/admin/export.csv')
def export_csv(req: Request, date: str | None = None):
    require_login(req, 'admin')
    day = date_str(date)
    with db() as con:
        rows = con.execute('''SELECT u.name,u.username,a.checked_at,a.method,a.distance_m,a.note,
                              a.fee_dollars,a.fee_paid,a.admin_excused,e.kind AS exemption_kind,e.reason AS exemption_reason,
                              e.requested_at AS exemption_requested_at,e.waived AS exemption_waived,e.source AS exemption_source
                              FROM users u LEFT JOIN attendance a ON a.student_id=u.id AND a.attendance_date=?
                              LEFT JOIN exemptions e ON e.student_id=u.id AND e.practice_date=?
                              WHERE u.role='student' AND u.active=1 ORDER BY u.name COLLATE NOCASE''', (day,day)).fetchall()
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(['Name', 'Username', 'Date', 'Status', 'Checked at', 'Late Fee (USD)', 'Fine Received', 'Method', 'Distance (m)', 'Note', 'Exemption Type', 'Notified At', 'Exemption Reason'])
    for r in rows:
        if (r['exemption_kind'] and r['exemption_waived']) or r['admin_excused']:
            status = ('Present (excused)' if r['checked_at'] else
                      ('Excused absence' if r['exemption_kind']=='absence' else 'Absent (late fee waived; no check-in)'))
        else:
            status = 'Present' if r['checked_at'] else 'Absent'
            if r['exemption_kind'] and r['exemption_waived']==0:
                status += ' (late notice, not excused)'
        writer.writerow([r['name'], r['username'], day, status,
                         r['checked_at'] or '', r['fee_dollars'] or 0, 'Yes' if r['fee_paid'] else 'No', r['method'] or '',
                         r['distance_m'] if r['distance_m'] is not None else '', r['note'] or '',
                         r['exemption_kind'] or '', r['exemption_requested_at'] or '', r['exemption_reason'] or ''])
    content = '\ufeff' + buffer.getvalue()  # UTF-8 BOM keeps Korean names intact in Excel.
    return Response(content=content, media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="courtcheck-{day}.csv"',
                             'Cache-Control': 'no-store'})


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    return JSONResponse({'detail': exc.detail}, status_code=exc.status_code)


class PasswordChangePayload(BaseModel):
    old_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


@app.post('/api/me/password')
def change_password(payload: PasswordChangePayload, req: Request):
    user = require_login(req)
    with db() as con:
        row = con.execute('SELECT password_hash FROM users WHERE id=?', (user['id'],)).fetchone()
        if not row or not verify_password(payload.old_password, row['password_hash']):
            raise HTTPException(403, '현재 비밀번호가 틀렸습니다.')
        con.execute('UPDATE users SET password_hash=? WHERE id=?',
                    (hash_password(payload.new_password), user['id']))
        con.execute('DELETE FROM sessions WHERE user_id=? AND id!=?', (user['id'], user['sid']))
    return {'ok': True}
