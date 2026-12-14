import calendar
import csv
import hashlib
import hmac
import io
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, Request, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fpdf import FPDF
from jinja2 import Environment, FileSystemLoader, select_autoescape

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get('PUNCH_DB', str(ROOT / 'attendance.db')))
TZ = ZoneInfo('Asia/Colombo')
SECURE = os.environ.get('PUNCH_HTTPS', '0') == '1'
app = FastAPI(title='PunchPoint', docs_url=None, redoc_url=None, openapi_url=None)
app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')
tpl = Environment(loader=FileSystemLoader(ROOT / 'templates'), autoescape=select_autoescape(['html']))

@contextmanager
def db():
    con = sqlite3.connect(DB, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()

def init_db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY, employee_code TEXT NOT NULL UNIQUE COLLATE NOCASE,
          name TEXT NOT NULL, department TEXT NOT NULL DEFAULT '', role TEXT NOT NULL CHECK(role IN ('admin','employee')),
          password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
          token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
          csrf TEXT NOT NULL, expires INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS shifts (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
          clock_in INTEGER NOT NULL, clock_out INTEGER, CHECK(clock_out IS NULL OR clock_out>=clock_in)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_shift ON shifts(user_id) WHERE clock_out IS NULL;
        CREATE TABLE IF NOT EXISTS daily_shifts (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
          shift_date TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL,
          label TEXT NOT NULL DEFAULT '', UNIQUE(user_id, shift_date)
        );
        CREATE TABLE IF NOT EXISTS settings (
          key TEXT PRIMARY KEY, value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS audit (
          id INTEGER PRIMARY KEY, actor_id INTEGER NOT NULL REFERENCES users(id),
          event TEXT NOT NULL, detail TEXT NOT NULL, happened_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS login_attempts (client TEXT NOT NULL, attempted_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS attempts_client ON login_attempts(client,attempted_at);
        ''')
        cols = {r[1] for r in c.execute('PRAGMA table_info(shifts)').fetchall()}
        for col in ('in_lat', 'in_lon', 'out_lat', 'out_lon'):
            if col not in cols:
                c.execute(f'ALTER TABLE shifts ADD COLUMN {col} REAL')

def password_hash(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', pw.encode(), bytes.fromhex(salt), 600_000).hex()
    return salt + ':' + digest

def verify(pw, stored):
    return hmac.compare_digest(password_hash(pw, stored.split(':')[0]), stored)

def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()

def now(): return int(time.time())
def localdate(): return datetime.now(TZ).date()
def time_label(ts): return datetime.fromtimestamp(ts, TZ).strftime('%I:%M %p') if ts is not None else '-'
def date_label(ts): return datetime.fromtimestamp(ts, TZ).strftime('%d %b %Y')
def duration(row):
    n = max(0, ((row['clock_out'] if row['clock_out'] is not None else now()) - row['clock_in']) // 60)
    return f'{n//60}h {n%60:02d}m'
def local_bounds(start, end):
    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
        if a>b or (b-a).days>366: raise ValueError()
        return int(datetime.combine(a, datetime.min.time(), TZ).timestamp()), int(datetime.combine(b+timedelta(days=1), datetime.min.time(), TZ).timestamp())
    except ValueError: raise HTTPException(400, 'Choose a valid date range of up to 367 days.')

def audit(c, user_id, event, detail):
    c.execute('INSERT INTO audit(actor_id,event,detail,happened_at) VALUES(?,?,?,?)', (user_id,event,detail,now()))

def current(request):
    token = request.cookies.get('punch_session', '')
    if not token: return None
    with db() as c:
        return c.execute('SELECT u.*,s.csrf FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires>? AND u.active=1', (token_hash(token),now())).fetchone()

def required(request, admin=False):
    u = current(request)
    if not u: raise HTTPException(401,'Please sign in again.')
    if admin and u['role']!='admin': raise HTTPException(403,'Administrator access required.')
    return u

def check_csrf(u, value):
    if not hmac.compare_digest(u['csrf'], value): raise HTTPException(403,'Invalid form token. Refresh and try again.')

def shift_time_label(hhmm):
    return datetime.strptime(hhmm, '%H:%M').strftime('%I:%M %p').lstrip('0').lower()

def parse_coords(lat_s, lon_s):
    lat_s, lon_s = (lat_s or '').strip(), (lon_s or '').strip()
    if not lat_s or not lon_s:
        return None, None
    try:
        lat, lon = float(lat_s), float(lon_s)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or math.isnan(lat) or math.isnan(lon):
            return None, None
        return round(lat, 6), round(lon, 6)
    except ValueError:
        return None, None

def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))

def get_office(c):
    rows = {r['key']: r['value'] for r in c.execute("SELECT key, value FROM settings WHERE key IN ('office_lat','office_lon','office_radius_m')").fetchall()}
    if 'office_lat' in rows and 'office_lon' in rows:
        try:
            return {'lat': float(rows['office_lat']), 'lon': float(rows['office_lon']), 'radius_m': int(rows.get('office_radius_m', '200'))}
        except ValueError:
            return None
    return None

def loc_status(lat, lon, office):
    if lat is None or lon is None:
        return ''
    if office:
        km = haversine_km(lat, lon, office['lat'], office['lon'])
        tag = 'On-site' if km * 1000 <= office['radius_m'] else 'Off-site'
        return f'{tag} · {km:.1f} km'
    return f'{lat:.4f}, {lon:.4f}'

def page(name, **kw):
    return HTMLResponse(tpl.get_template(name).render(time_label=time_label, date_label=date_label, duration=duration, shift_time_label=shift_time_label, loc_status=loc_status, **kw))
def redirect(path): return RedirectResponse(path, status_code=303)

@app.middleware('http')
async def headers(request, call_next):
    response = await call_next(request)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'same-origin'
    response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
    return response

def bootstrap_admin():
    code = os.environ.get('PUNCH_ADMIN_CODE', '').strip()
    pw = os.environ.get('PUNCH_ADMIN_PASSWORD', '')
    name = os.environ.get('PUNCH_ADMIN_NAME', 'Administrator').strip() or 'Administrator'
    if not code or not pw:
        return
    if not 1 <= len(code) <= 40 or not 1 <= len(name) <= 100 or not 12 <= len(pw) <= 256:
        return
    with db() as c:
        if not c.execute("SELECT 1 FROM users WHERE role='admin'").fetchone():
            c.execute("INSERT INTO users(employee_code,name,role,password_hash,created_at) VALUES(?,?,'admin',?,?)", (code, name, password_hash(pw), now()))

@app.on_event('startup')
def startup():
    init_db()
    bootstrap_admin()

@app.get('/', response_class=HTMLResponse)
def home(request: Request):
    u=current(request)
    if not u: return redirect('/login')
    return redirect('/admin' if u['role']=='admin' else '/me')

@app.get('/login')
def login_page(request: Request):
    if current(request): return redirect('/')
    nonce=secrets.token_urlsafe(32)
    response=page('login.html', user=None, nonce=nonce, error=None)
    response.set_cookie('punch_login', nonce, max_age=900, httponly=True, secure=SECURE, samesite='strict')
    return response

@app.post('/login')
def login(request: Request, code: str=Form(...), password: str=Form(...), nonce: str=Form(...)):
    if not nonce or not hmac.compare_digest(request.cookies.get('punch_login',''),nonce): raise HTTPException(403,'Refresh sign-in page.')
    client = request.client.host if request.client else 'unknown'
    with db() as c:
        c.execute('DELETE FROM login_attempts WHERE attempted_at<?',(now()-900,))
        count=c.execute('SELECT count(*) FROM login_attempts WHERE client=?',(client,)).fetchone()[0]
        if count>=15: raise HTTPException(429,'Too many sign-in attempts. Try again in 15 minutes.')
        c.execute('INSERT INTO login_attempts VALUES(?,?)',(client,now()))
        u=c.execute('SELECT * FROM users WHERE employee_code=? AND active=1',(code.strip(),)).fetchone()
        valid = len(password)<=256 and verify(password, u['password_hash'] if u else '0'*32+':'+'0'*64)
        if not u or not valid:
            return page('login.html', user=None, nonce=nonce, error='Invalid employee code or password.')
        c.execute('DELETE FROM sessions WHERE expires<?',(now(),))
        token=secrets.token_urlsafe(32)
        c.execute('INSERT INTO sessions VALUES(?,?,?,?)',(token_hash(token),u['id'],secrets.token_urlsafe(32),now()+12*3600))
        audit(c,u['id'],'login','Successful sign-in')
    response=redirect('/')
    response.set_cookie('punch_session',token,max_age=12*3600,httponly=True,secure=SECURE,samesite='strict')
    response.delete_cookie('punch_login',secure=SECURE,samesite='strict')
    return response

@app.post('/logout')
def logout(request: Request, csrf: str=Form(...)):
    u=required(request); check_csrf(u,csrf)
    with db() as c: c.execute('DELETE FROM sessions WHERE token_hash=?',(token_hash(request.cookies['punch_session']),))
    response=redirect('/login'); response.delete_cookie('punch_session',secure=SECURE,samesite='strict'); return response

def build_calendar(c, u, month_str):
    today_dt = localdate()
    try:
        year, mon = map(int, month_str.split('-'))
        first_day = date(year, mon, 1)
    except (ValueError, AttributeError):
        first_day = today_dt.replace(day=1)
        year, mon = first_day.year, first_day.month
    days_in_month = calendar.monthrange(year, mon)[1]
    last_day = date(year, mon, days_in_month)
    start_ts = int(datetime.combine(first_day, datetime.min.time(), TZ).timestamp())
    end_ts = int(datetime.combine(last_day + timedelta(days=1), datetime.min.time(), TZ).timestamp())
    shifts = c.execute(
        'SELECT clock_in, clock_out FROM shifts WHERE user_id=? AND clock_in < ? AND (clock_out IS NULL OR clock_out >= ?)',
        (u['id'], end_ts, start_ts),
    ).fetchall()
    present_dates = set()
    total_secs = 0
    now_ts = now()
    for s in shifts:
        s_in = max(s['clock_in'], start_ts)
        s_out = min(s['clock_out'] if s['clock_out'] is not None else now_ts, end_ts)
        if s_out > s_in:
            total_secs += (s_out - s_in)
        in_d = datetime.fromtimestamp(s['clock_in'], TZ).date()
        out_d = datetime.fromtimestamp(s['clock_out'], TZ).date() if s['clock_out'] is not None else today_dt
        cur = max(first_day, in_d)
        lim = min(last_day, out_d)
        while cur <= lim:
            present_dates.add(cur)
            cur += timedelta(days=1)
    joined_date = datetime.fromtimestamp(u['created_at'], TZ).date()
    cal = calendar.Calendar(firstweekday=6)
    weeks = []
    present_count = 0
    absent_count = 0
    for week in cal.monthdatescalendar(year, mon):
        row = []
        for d in week:
            if d.month != mon:
                row.append({'day': d.day, 'in_month': False, 'status': 'out', 'label': '', 'is_today': False})
            elif d in present_dates:
                present_count += 1
                row.append({'day': d.day, 'in_month': True, 'status': 'present', 'label': 'Present', 'is_today': d == today_dt})
            elif d < joined_date or d > today_dt:
                row.append({'day': d.day, 'in_month': True, 'status': 'na', 'label': '', 'is_today': d == today_dt})
            elif d == today_dt:
                row.append({'day': d.day, 'in_month': True, 'status': 'pending', 'label': 'Today', 'is_today': True})
            else:
                absent_count += 1
                row.append({'day': d.day, 'in_month': True, 'status': 'absent', 'label': 'Absent', 'is_today': False})
        weeks.append(row)
    prev_m = (first_day - timedelta(days=1)).strftime('%Y-%m')
    next_m = (last_day + timedelta(days=1)).strftime('%Y-%m')
    return {
        'label': first_day.strftime('%B %Y'),
        'month': first_day.strftime('%Y-%m'),
        'prev_month': prev_m,
        'next_month': next_m,
        'weeks': weeks,
        'present_count': present_count,
        'absent_count': absent_count,
        'worked_hours': f'{total_secs / 3600:.1f}h',
    }

@app.get('/me')
def employee(request: Request, message: str='', month: str='', tab: str='home'):
    u=required(request)
    if u['role']!='employee': return redirect('/admin')
    if tab not in ('home', 'time', 'history', 'me'):
        tab = 'home'
    hr = datetime.now(TZ).hour
    greeting = 'Good morning' if hr < 12 else ('Good afternoon' if hr < 17 else 'Good evening')
    with db() as c:
        active=c.execute('SELECT * FROM shifts WHERE user_id=? AND clock_out IS NULL',(u['id'],)).fetchone()
        rows=c.execute('SELECT * FROM shifts WHERE user_id=? ORDER BY clock_in DESC LIMIT 30',(u['id'],)).fetchall()
        today_shift=c.execute('SELECT * FROM daily_shifts WHERE user_id=? AND shift_date=?',(u['id'], localdate().isoformat())).fetchone()
        office=get_office(c)
        cal=build_calendar(c, u, month)
    return page('employee.html',user=u,active=active,rows=rows,today_shift=today_shift,office=office,cal=cal,tab=tab,greeting=greeting,today=localdate().strftime('%A %d %B'),message={'in':'Clock-in recorded.','out':'Clock-out recorded.','state':'Attendance already updated.','location_required':'Location access is required before clocking in.'}.get(message,''))

@app.post('/punch')
def punch(request: Request, action: str=Form(...), csrf: str=Form(...), lat: str=Form(''), lon: str=Form('')):
    u=required(request); check_csrf(u,csrf)
    if u['role']!='employee': raise HTTPException(403,'Employee account required.')
    if action not in ('in','out'): raise HTTPException(400,'Invalid punch action.')
    plat, plon = parse_coords(lat, lon)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        active=c.execute('SELECT * FROM shifts WHERE user_id=? AND clock_out IS NULL',(u['id'],)).fetchone()
        ts=now()
        if action=='in' and not active:
            if plat is None or plon is None:
                return redirect('/me?message=location_required')
            c.execute('INSERT INTO shifts(user_id,clock_in,in_lat,in_lon) VALUES(?,?,?,?)',(u['id'],ts,plat,plon))
        elif action=='out' and active:
            c.execute('UPDATE shifts SET clock_out=?, out_lat=?, out_lon=? WHERE id=?',(max(ts,active['clock_in']),plat,plon,active['id']))
        else: return redirect('/me?message=state')
        loc_note = f' ({plat}, {plon})' if plat is not None else ''
        audit(c,u['id'],'punch_'+action,'Employee self-service punch'+loc_note)
    return redirect('/me?message='+action)

def report_rows(c, start, end, uid=None):
    a,b=local_bounds(start,end)
    if uid is not None:
        return c.execute('SELECT s.*,u.name,u.employee_code,u.department FROM shifts s JOIN users u ON u.id=s.user_id WHERE s.clock_in>=? AND s.clock_in<? AND s.user_id=? ORDER BY s.clock_in DESC',(a,b,uid)).fetchall()
    return c.execute('SELECT s.*,u.name,u.employee_code,u.department FROM shifts s JOIN users u ON u.id=s.user_id WHERE s.clock_in>=? AND s.clock_in<? ORDER BY s.clock_in DESC',(a,b)).fetchall()

def parse_uid(uid_str):
    s = (uid_str or '').strip()
    return int(s) if s.isdigit() else None

@app.get('/admin')
def admin(request: Request, start: str='', end: str='', uid: str='', message: str=''):
    u=required(request,True); today=localdate().isoformat(); start=start or today; end=end or today
    selected_uid = parse_uid(uid)
    a,b=local_bounds(today,today)
    with db() as c:
        total=c.execute("SELECT count(*) FROM users WHERE role='employee' AND active=1").fetchone()[0]
        present=c.execute("SELECT count(DISTINCT s.user_id) FROM shifts s JOIN users u ON u.id=s.user_id WHERE u.active=1 AND u.role='employee' AND s.clock_in<? AND (s.clock_out IS NULL OR s.clock_out>?)",(b,a)).fetchone()[0]
        working=c.execute("SELECT count(*) FROM shifts s JOIN users u ON u.id=s.user_id WHERE u.active=1 AND u.role='employee' AND s.clock_out IS NULL").fetchone()[0]
        rows=report_rows(c,start,end,selected_uid)
        if selected_uid is not None:
            daily_shifts=c.execute('SELECT d.*,u.name,u.employee_code FROM daily_shifts d JOIN users u ON u.id=d.user_id WHERE d.shift_date>=? AND d.shift_date<=? AND d.user_id=? ORDER BY d.shift_date DESC, u.name ASC',(start,end,selected_uid)).fetchall()
        else:
            daily_shifts=c.execute('SELECT d.*,u.name,u.employee_code FROM daily_shifts d JOIN users u ON u.id=d.user_id WHERE d.shift_date>=? AND d.shift_date<=? ORDER BY d.shift_date DESC, u.name ASC',(start,end)).fetchall()
        employees=c.execute("SELECT id,name,employee_code,department,active FROM users WHERE role='employee' ORDER BY name").fetchall()
        office=get_office(c)
    return page('admin.html',user=u,total=total,present=present,working=working,rows=rows,daily_shifts=daily_shifts,employees=employees,selected_uid=selected_uid,office=office,start=start,end=end,today_iso=today,message={'created':'Employee account created.','duplicate':'Employee code already exists.','reset':'Password reset. Sessions revoked.','updated':'Employee status updated.','recorded':'Attendance record saved.','open_shift':'Employee already has an open shift. Enter a clock-out time.','invalid_time':'Enter a valid clock-in and clock-out date/time.','bad_range':'Clock-out must be at or after clock-in.','shift_saved':'Daily shift saved.','shift_deleted':'Daily shift removed.','office_saved':'Office location saved.','office_cleared':'Office location cleared.'}.get(message,''))

@app.post('/admin/office-location')
def save_office_location(request: Request, lat: str=Form(''), lon: str=Form(''), radius_m: str=Form('200'), clear: str=Form(''), csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    with db() as c:
        if clear == '1' or (not lat.strip() and not lon.strip()):
            c.execute("DELETE FROM settings WHERE key IN ('office_lat','office_lon','office_radius_m')")
            audit(c,u['id'],'office_location_cleared','Cleared office coordinates')
            return redirect('/admin?message=office_cleared')
        olat, olon = parse_coords(lat, lon)
        if olat is None:
            return redirect('/admin?message=invalid_time')
        try:
            rad = max(20, min(50000, int(radius_m.strip() or '200')))
        except ValueError:
            rad = 200
        for k, v in (('office_lat', str(olat)), ('office_lon', str(olon)), ('office_radius_m', str(rad))):
            c.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value', (k, v))
        audit(c,u['id'],'office_location_saved',f'{olat}, {olon} ({rad}m)')
    return redirect('/admin?message=office_saved')

@app.post('/admin/daily-shifts')
def save_daily_shift(request: Request, uid: int=Form(...), shift_date: str=Form(...), start_time: str=Form(...), end_time: str=Form(...), label: str=Form(''), csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    label=label.strip()
    try:
        d_iso = date.fromisoformat(shift_date.strip()).isoformat()
        t_in = datetime.strptime(start_time.strip(), '%H:%M').strftime('%H:%M')
        t_out = datetime.strptime(end_time.strip(), '%H:%M').strftime('%H:%M')
    except ValueError:
        return redirect('/admin?message=invalid_time')
    if len(label) > 60:
        raise HTTPException(400, 'Shift label must be 60 characters or fewer.')
    with db() as c:
        target=c.execute("SELECT * FROM users WHERE id=? AND role='employee'",(uid,)).fetchone()
        if not target: raise HTTPException(404,'Employee not found.')
        c.execute(
            'INSERT INTO daily_shifts(user_id,shift_date,start_time,end_time,label) VALUES(?,?,?,?,?) ON CONFLICT(user_id,shift_date) DO UPDATE SET start_time=excluded.start_time, end_time=excluded.end_time, label=excluded.label',
            (uid, d_iso, t_in, t_out, label),
        )
        audit(c,u['id'],'daily_shift_saved',f"{target['employee_code']} {d_iso} {t_in}-{t_out}")
    return redirect('/admin?message=shift_saved')

@app.post('/admin/daily-shifts/{sid}/delete')
def delete_daily_shift(sid: int, request: Request, csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    with db() as c:
        row=c.execute('SELECT d.*,u.employee_code FROM daily_shifts d JOIN users u ON u.id=d.user_id WHERE d.id=?',(sid,)).fetchone()
        if not row: raise HTTPException(404,'Daily shift not found.')
        c.execute('DELETE FROM daily_shifts WHERE id=?',(sid,))
        audit(c,u['id'],'daily_shift_deleted',f"{row['employee_code']} {row['shift_date']}")
    return redirect('/admin?message=shift_deleted')

def parse_local_dt(value):
    dt = datetime.fromisoformat(value.strip())
    return int((dt if dt.tzinfo else dt.replace(tzinfo=TZ)).timestamp())

@app.post('/admin/attendance')
def record_attendance(request: Request, uid: int=Form(...), clock_in: str=Form(...), clock_out: str=Form(''), csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    try:
        in_ts = parse_local_dt(clock_in)
        out_ts = parse_local_dt(clock_out) if clock_out.strip() else None
    except ValueError:
        return redirect('/admin?message=invalid_time')
    if out_ts is not None and out_ts < in_ts:
        return redirect('/admin?message=bad_range')
    with db() as c:
        target=c.execute("SELECT * FROM users WHERE id=? AND role='employee'",(uid,)).fetchone()
        if not target: raise HTTPException(404,'Employee not found.')
        if out_ts is None and c.execute('SELECT 1 FROM shifts WHERE user_id=? AND clock_out IS NULL',(uid,)).fetchone():
            return redirect('/admin?message=open_shift')
        c.execute('INSERT INTO shifts(user_id,clock_in,clock_out) VALUES(?,?,?)',(uid,in_ts,out_ts))
        audit(c,u['id'],'attendance_recorded',f"{target['employee_code']} ({clock_in.strip()} -> {clock_out.strip() or 'open'})")
    return redirect('/admin?message=recorded')

@app.post('/admin/employees')
def add_employee(request: Request, code: str=Form(...), name: str=Form(...), department: str=Form(''), password: str=Form(...), csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    code=code.strip(); name=name.strip(); department=department.strip()
    if not 1<=len(code)<=40 or not 1<=len(name)<=100 or len(department)>100 or not 12<=len(password)<=256: raise HTTPException(400,'Use a valid employee code, name, and password of 12 to 256 characters.')
    try:
        with db() as c:
            c.execute("INSERT INTO users(employee_code,name,department,role,password_hash,created_at) VALUES(?,?,?,'employee',?,?)",(code,name,department,password_hash(password),now()))
            audit(c,u['id'],'employee_created',code)
    except sqlite3.IntegrityError: return redirect('/admin?message=duplicate')
    return redirect('/admin?message=created')

@app.post('/admin/employees/{uid}/reset')
def reset_password(uid: int,request: Request,password: str=Form(...),csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    if not 12<=len(password)<=256: raise HTTPException(400,'Use a password of 12 to 256 characters.')
    with db() as c:
        target=c.execute("SELECT * FROM users WHERE id=? AND role='employee'",(uid,)).fetchone()
        if not target: raise HTTPException(404,'Employee not found.')
        c.execute('UPDATE users SET password_hash=? WHERE id=?',(password_hash(password),uid))
        c.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
        audit(c,u['id'],'password_reset',target['employee_code'])
    return redirect('/admin?message=reset')

@app.post('/admin/employees/{uid}/toggle')
def toggle(uid: int,request: Request,csrf: str=Form(...)):
    u=required(request,True); check_csrf(u,csrf)
    with db() as c:
        target=c.execute("SELECT * FROM users WHERE id=? AND role='employee'",(uid,)).fetchone()
        if not target: raise HTTPException(404,'Employee not found.')
        if target['active'] and c.execute('SELECT 1 FROM shifts WHERE user_id=? AND clock_out IS NULL',(uid,)).fetchone(): raise HTTPException(409,'Employee must clock out before deactivation.')
        c.execute('UPDATE users SET active=1-active WHERE id=?',(uid,))
        c.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
        audit(c,u['id'],'employee_status_changed',target['employee_code'])
    return redirect('/admin?message=updated')

@app.get('/admin/export')
def export(request: Request,start: str,end: str, uid: str=''):
    u=required(request,True)
    selected_uid = parse_uid(uid)
    with db() as c:
        rows=report_rows(c,start,end,selected_uid); audit(c,u['id'],'attendance_export',start+' to '+end+(f' uid={selected_uid}' if selected_uid else ''))
    out=io.StringIO(); w=csv.writer(out)
    w.writerow(['Employee code','Name','Department','Clock in (Asia/Colombo)','Clock out (Asia/Colombo)','Completed minutes','Status','Clock in location','Clock out location'])
    def safe(v):
        v=str(v); return "'"+v if v.lstrip().startswith(('=','+','-','@')) or v.startswith(('\t','\r','\n')) else v
    def stamp(t): return datetime.fromtimestamp(t,TZ).isoformat() if t is not None else ''
    def coord(la, lo): return f'{la},{lo}' if la is not None and lo is not None else ''
    for r in rows:
        w.writerow([safe(r['employee_code']),safe(r['name']),safe(r['department']),stamp(r['clock_in']),stamp(r['clock_out']), (r['clock_out']-r['clock_in'])//60 if r['clock_out'] is not None else '', 'Complete' if r['clock_out'] is not None else 'Open', coord(r['in_lat'],r['in_lon']), coord(r['out_lat'],r['out_lon'])])
    return Response('\ufeff'+out.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="attendance.csv"'})

@app.get('/admin/export-pdf')
def export_pdf(request: Request, start: str, end: str, uid: str=''):
    u=required(request,True)
    selected_uid = parse_uid(uid)
    with db() as c:
        rows=report_rows(c,start,end,selected_uid)
        office=get_office(c)
        audit(c,u['id'],'attendance_export_pdf',start+' to '+end+(f' uid={selected_uid}' if selected_uid else ''))
    def pdf_txt(v):
        return str(v or '').replace('·', '-').encode('latin-1', 'replace').decode('latin-1')
    pdf = FPDF(orientation='L', unit='mm', format='A4')
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()
    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 8, 'PunchPoint - Attendance Report', new_x='LMARGIN', new_y='NEXT')
    pdf.set_font('Helvetica', '', 10)
    gen = datetime.now(TZ).strftime('%d %b %Y %I:%M %p')
    pdf.cell(0, 6, pdf_txt(f'Range: {start} to {end}  |  Records: {len(rows)}  |  Generated: {gen} (Asia/Colombo)'), new_x='LMARGIN', new_y='NEXT')
    pdf.ln(3)
    cols = [('Employee', 56), ('Department', 34), ('Date', 28), ('Clock In', 24), ('Clock Out', 32), ('Duration', 22), ('Location', 81)]
    pdf.set_fill_color(8, 111, 104)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font('Helvetica', 'B', 9)
    for title, w in cols:
        pdf.cell(w, 8, title, border=1, fill=True)
    pdf.ln()
    pdf.set_text_color(24, 42, 56)
    pdf.set_font('Helvetica', '', 9)
    for r in rows:
        out_str = time_label(r['clock_out']) if r['clock_out'] is not None else 'Open'
        loc_str = loc_status(r['in_lat'], r['in_lon'], office) or '-'
        vals = [f"{r['name']} ({r['employee_code']})", r['department'] or '-', date_label(r['clock_in']), time_label(r['clock_in']), out_str, duration(r), loc_str]
        for (_, w), val in zip(cols, vals):
            pdf.cell(w, 7, pdf_txt(val)[:42], border=1)
        pdf.ln()
    if not rows:
        pdf.cell(sum(w for _, w in cols), 8, 'No records in this date range.', border=1, align='C')
    return Response(bytes(pdf.output()), media_type='application/pdf', headers={'Content-Disposition': 'attachment; filename="attendance.pdf"'})

@app.get('/admin/audit')
def audit_page(request: Request):
    u=required(request,True)
    with db() as c: rows=c.execute('SELECT a.*,u.name FROM audit a JOIN users u ON u.id=a.actor_id ORDER BY a.id DESC LIMIT 200').fetchall()
    return page('audit.html',user=u,rows=rows)
