import psycopg, os, json, secrets, hashlib, hmac, time, re, io, uuid, warnings, traceback, threading
from pathlib import Path
from datetime import date
from contextlib import contextmanager
from html import escape
from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File, Form, Request, Query
from fastapi.responses import Response, StreamingResponse, JSONResponse
from fastapi.concurrency import run_in_threadpool
from urllib.parse import quote
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv
from PIL import Image, ImageOps
from pypdf import PdfReader
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image as PDFImage, Table
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / '.env')  # only used locally; on Vercel the dashboard variables are used
THEMES = ['Doraemon', 'Shinchan', 'Harry Potter', 'Scooby-Doo', 'Pokémon', 'Ben 10']
FIELDS = ['full_name', 'department', 'roll_no', 'register_no', 'dob', 'phone', 'email', 'address', 'aadhaar', 'pan', 'bio']
LIMIT = 4 * 1024 * 1024  # Vercel rejects requests over 4.5 MB
Image.MAX_IMAGE_PIXELS = 25_000_000


# ---------- database helpers ----------
class Row(dict):
    def __getitem__(self, k):
        return list(self.values())[k] if isinstance(k, int) else super().__getitem__(k)


def row_factory(cur):
    if cur.description is None:
        return lambda vals: vals
    cols = [d.name for d in cur.description]
    return lambda vals: Row(zip(cols, vals))


class Conn:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, params=()):
        if sql.strip().upper().startswith('BEGIN'):
            return self.raw.execute('SELECT pg_advisory_xact_lock(7)')
        return self.raw.execute(sql.replace('%', '%%').replace('?', '%s'), params)

    def executescript(self, script):
        for part in script.split(';'):
            if part.strip():
                self.raw.execute(part)


def dsn():
    url = os.environ.get('DATABASE_URL', '').strip().strip('"\'')
    if not url:
        raise RuntimeError('DATABASE_URL is not set')
    return url


@contextmanager
def db():
    with psycopg.connect(dsn(), row_factory=row_factory, prepare_threshold=None, connect_timeout=10) as raw:
        yield Conn(raw)


def digest(code, salt):
    return hashlib.scrypt(code.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def seed(reset=False):
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS members(id INTEGER PRIMARY KEY, theme TEXT, salt TEXT, hash TEXT, profile TEXT, photo TEXT);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, member INTEGER REFERENCES members(id), expires DOUBLE PRECISION);
        CREATE TABLE IF NOT EXISTS attempts(ip TEXT PRIMARY KEY, count INTEGER, until DOUBLE PRECISION);
        CREATE TABLE IF NOT EXISTS items(id SERIAL PRIMARY KEY, member INTEGER REFERENCES members(id), section INTEGER, title TEXT, description TEXT, day TEXT);
        CREATE TABLE IF NOT EXISTS files(id TEXT PRIMARY KEY, item INTEGER REFERENCES items(id) ON DELETE CASCADE, name TEXT, path TEXT, mime TEXT, private INTEGER);
        CREATE TABLE IF NOT EXISTS blobs(path TEXT PRIMARY KEY, data BYTEA NOT NULL);''')
        # Block Supabase's public Data API; this backend connects as the table owner.
        for t in ('members', 'sessions', 'attempts', 'items', 'files', 'blobs'):
            c.execute(f'ALTER TABLE {t} ENABLE ROW LEVEL SECURITY')
        if c.execute('SELECT count(*) FROM members').fetchone()[0] == 6 and not reset:
            return
        codes = [x.strip() for x in os.getenv('MEMBER_CODES', '').split(',')]
        if len(codes) != 6 or len(set(codes)) != 6 or any(len(x) < 10 or len(x) > 128 for x in codes):
            raise RuntimeError('Set six distinct MEMBER_CODES (comma separated, 10-128 characters each)')
        for i, (theme, code) in enumerate(zip(THEMES, codes), 1):
            salt = secrets.token_hex(16)
            profile = {k: '' for k in FIELDS}
            profile.update(full_name=f'Member {i}', custom=[], reveal_ids=False)
            c.execute('INSERT INTO members VALUES(?,?,?,?,?,NULL) ON CONFLICT(id) DO UPDATE SET salt=excluded.salt,hash=excluded.hash',
                      (i, theme, salt, digest(code, salt), json.dumps(profile)))
        c.execute('DELETE FROM sessions')


def init2():
    with db() as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS messages(id SERIAL PRIMARY KEY,sender INTEGER,recipient INTEGER,body TEXT,ts DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS announcements(id SERIAL PRIMARY KEY,author INTEGER,title TEXT,body TEXT,pinned INTEGER,ts DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS works(id SERIAL PRIMARY KEY,title TEXT,description TEXT,assignee INTEGER,creator INTEGER,status TEXT,due TEXT,ts DOUBLE PRECISION);''')
    with db() as c:
        for t in ('messages', 'announcements', 'works'):
            c.execute(f'ALTER TABLE {t} ENABLE ROW LEVEL SECURITY')


# Tables are created lazily on the first /api request (once per warm instance),
# so a setup problem shows up as a readable error instead of crashing the whole app.
_ready = False
_lock = threading.Lock()


def ensure_ready():
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        with db() as c:
            have = c.execute("SELECT to_regclass('public.members') IS NOT NULL AND to_regclass('public.works') IS NOT NULL").fetchone()[0]
            done = have and c.execute('SELECT count(*) FROM members').fetchone()[0] == 6
        if not done:
            seed()
            init2()
        _ready = True

# ---------- app ----------
app = FastAPI(title='Six | Team portal')


@app.middleware('http')
async def lazy_setup(request: Request, call_next):
    p = request.url.path
    if p.startswith('/api/') and p != '/api/health' and request.method != 'OPTIONS':
        try:
            await run_in_threadpool(ensure_ready)
        except Exception as e:
            traceback.print_exc()  # full traceback appears in Vercel > Logs
            return JSONResponse({'detail': f'Server setup failed ({type(e).__name__}). Check the Vercel logs.'}, status_code=500)
    return await call_next(request)


# Added AFTER the middleware above so CORS is the outermost layer and error responses still carry CORS headers.
ORIGINS = [o.strip().rstrip('/') for o in os.getenv('FRONTEND_ORIGINS', 'http://localhost:5173,http://127.0.0.1:5173').split(',') if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=ORIGINS, allow_methods=['*'], allow_headers=['*'])


@app.get('/')
def root():
    return {'ok': True, 'service': 'team-portal-api'}


@app.get('/api/health')
def health():
    return {'ok': True}


def token_hash(t):
    return hashlib.sha256(t.encode()).hexdigest()


def auth(authorization: str = Header(default='')):
    with db() as c:
        r = c.execute('SELECT member FROM sessions WHERE token=? AND expires>?', (token_hash(authorization.removeprefix('Bearer ')), time.time())).fetchone()
    if not r:
        raise HTTPException(401, 'Please sign in again')
    return r['member']


def owner(mid, me):
    if mid != me:
        raise HTTPException(403, 'Only the owner can change this profile')


def member(c, mid):
    r = c.execute('SELECT * FROM members WHERE id=?', (mid,)).fetchone()
    if not r:
        raise HTTPException(404, 'Member not found')
    return r


def item(c, i):
    r = c.execute('SELECT * FROM items WHERE id=?', (i,)).fetchone()
    if not r:
        raise HTTPException(404, 'Item not found')
    return r


class Login(BaseModel):
    code: str = Field(max_length=128)


@app.post('/api/login')
def login(body: Login, request: Request):
    ip = (request.headers.get('x-real-ip') if os.getenv('VERCEL') else None) or (request.client.host if request.client else 'unknown')
    now = time.time()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        a = c.execute('SELECT * FROM attempts WHERE ip=?', (ip,)).fetchone()
        if a and a['until'] > now and a['count'] >= 5:
            raise HTTPException(429, 'Too many attempts. Try again in 15 minutes.')
        match = None
        for r in c.execute('SELECT * FROM members'):
            if hmac.compare_digest(digest(body.code, r['salt']), r['hash']):
                match = r['id']
        if match:
            t = secrets.token_urlsafe(32)
            c.execute('DELETE FROM attempts WHERE ip=?', (ip,))
            c.execute('DELETE FROM sessions WHERE expires<?', (now,))
            c.execute('INSERT INTO sessions VALUES(?,?,?)', (token_hash(t), match, now + 86400))
            return {'token': t, 'member': match}
        count = a['count'] + 1 if a and a['until'] > now else 1
        c.execute('INSERT INTO attempts VALUES(?,?,?) ON CONFLICT(ip) DO UPDATE SET count=excluded.count,until=excluded.until',
                  (ip, count, a['until'] if count > 1 else now + 900))
    raise HTTPException(401, 'Invalid access code')


@app.post('/api/logout')
def logout(authorization: str = Header(default='')):
    with db() as c:
        c.execute('DELETE FROM sessions WHERE token=?', (token_hash(authorization.removeprefix('Bearer ')),))
    return {'ok': True}


@app.get('/api/members')
def members(me=Depends(auth)):
    with db() as c:
        return [dict(id=r['id'], theme=r['theme'], name=json.loads(r['profile'])['full_name'], photo=bool(r['photo'])) for r in c.execute('SELECT * FROM members ORDER BY id')]


def visible(p, me, mid):
    if me != mid and not p.get('reveal_ids'):
        if p['aadhaar']:
            p['aadhaar'] = 'XXXX XXXX ' + p['aadhaar'][-4:]
        if p['pan']:
            p['pan'] = 'XXXXX' + p['pan'][5:9] + 'X'
    return p


@app.get('/api/members/{mid}')
def profile(mid: int, me=Depends(auth)):
    with db() as c:
        r = member(c, mid)
        p = visible(json.loads(r['profile']), me, mid)
        items = []
        for it in c.execute('SELECT * FROM items WHERE member=? ORDER BY day DESC,id DESC', (mid,)):
            d = dict(it)
            d['files'] = [dict(id=f['id'], name=f['name'], mime=f['mime'], private=bool(f['private']))
                          for f in c.execute('SELECT * FROM files WHERE item=?', (it['id'],))
                          if not f['private'] or me == mid or p['reveal_ids']]
            items.append(d)
        return dict(id=mid, theme=r['theme'], photo=bool(r['photo']), profile=p, items=items)


class Custom(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    value: str = Field(max_length=1000)


class Profile(BaseModel):
    full_name: str = Field(min_length=1, max_length=120)
    department: str = ''
    roll_no: str = ''
    register_no: str = ''
    dob: str = ''
    phone: str = ''
    email: str = ''
    address: str = ''
    aadhaar: str = ''
    pan: str = ''
    bio: str = ''
    custom: list[Custom] = Field(default_factory=list, max_length=30)
    reveal_ids: bool = False


@app.put('/api/members/{mid}')
def update(mid: int, p: Profile, me=Depends(auth)):
    owner(mid, me)
    d = p.model_dump()
    if any(len(d[k]) > 4000 for k in FIELDS):
        raise HTTPException(422, 'Field too long')
    if p.aadhaar and not re.fullmatch(r'[0-9]{12}', p.aadhaar):
        raise HTTPException(422, 'Aadhaar must contain 12 digits')
    if p.pan and not re.fullmatch(r'[A-Z]{5}[0-9]{4}[A-Z]', p.pan):
        raise HTTPException(422, 'Invalid PAN format')
    if p.email and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', p.email):
        raise HTTPException(422, 'Invalid email')
    if p.dob:
        try:
            date.fromisoformat(p.dob)
        except ValueError:
            raise HTTPException(422, 'Invalid date of birth')
    with db() as c:
        c.execute('UPDATE members SET profile=? WHERE id=?', (json.dumps(d), mid))
    return {'ok': True}


async def checked(file, photo=False):
    raw = await file.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise HTTPException(413, 'Maximum file size is 4 MB')
    ext = Path(file.filename or '').suffix.lower()
    try:
        if ext in ('.jpg', '.jpeg', '.png'):
            with warnings.catch_warnings():
                warnings.simplefilter('error', Image.DecompressionBombWarning)
                im = Image.open(io.BytesIO(raw))
                expected = 'PNG' if ext == '.png' else 'JPEG'
                if im.format != expected:
                    raise ValueError()
                im = ImageOps.exif_transpose(im).convert('RGB')
                im.thumbnail((600, 600) if photo else (4000, 4000))
                out = io.BytesIO()
                im.save(out, 'JPEG' if photo or expected == 'JPEG' else 'PNG', quality=85, optimize=True)
                raw = out.getvalue()
                ext = '.jpg' if photo or expected == 'JPEG' else '.png'
            if len(raw) > LIMIT:
                raise ValueError()
            return raw, ext, 'image/jpeg' if ext == '.jpg' else 'image/png'
        if not photo and ext == '.pdf' and raw.startswith(b'%PDF-'):
            reader = PdfReader(io.BytesIO(raw))
            len(reader.pages)
            return raw, '.pdf', 'application/pdf'
    except Exception:
        pass
    raise HTTPException(422, 'Invalid or unsupported file')


def save(mid, raw, ext):
    path = f'uploads/{mid}/{uuid.uuid4().hex}{ext}'
    with db() as c:
        c.execute('INSERT INTO blobs VALUES(?,?)', (path, raw))
    return path


def load(path):
    if not path:
        return None
    with db() as c:
        r = c.execute('SELECT data FROM blobs WHERE path=?', (path,)).fetchone()
    return bytes(r['data']) if r else None


def remove(path):
    if path:
        with db() as c:
            c.execute('DELETE FROM blobs WHERE path=?', (path,))


@app.post('/api/members/{mid}/photo')
async def photo(mid: int, file: UploadFile = File(...), me=Depends(auth)):
    owner(mid, me)
    raw, ext, _ = await checked(file, True)
    with db() as c:
        old = member(c, mid)['photo']
        path = save(mid, raw, ext)
        c.execute('UPDATE members SET photo=? WHERE id=?', (path, mid))
    remove(old)
    return {'ok': True}


@app.get('/api/members/{mid}/photo')
def get_photo(mid: int, me=Depends(auth)):
    with db() as c:
        path = member(c, mid)['photo']
    if not path:
        raise HTTPException(404, 'No photo')
    data = load(path)
    if data is None:
        raise HTTPException(404, 'No photo')
    return Response(data, media_type='image/jpeg', headers={'Cache-Control': 'private, no-store'})


class Item(BaseModel):
    section: int = Field(ge=1, le=3)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=4000)
    day: date | None = None


@app.post('/api/members/{mid}/items')
def add_item(mid: int, p: Item, me=Depends(auth)):
    owner(mid, me)
    with db() as c:
        i = c.execute('INSERT INTO items(member,section,title,description,day) VALUES(?,?,?,?,?) RETURNING id',
                      (mid, p.section, p.title, p.description, str(p.day or ''))).fetchone()['id']
    return {'id': i}


@app.put('/api/items/{iid}')
def edit_item(iid: int, p: Item, me=Depends(auth)):
    with db() as c:
        owner(item(c, iid)['member'], me)
        c.execute('UPDATE items SET section=?,title=?,description=?,day=? WHERE id=?', (p.section, p.title, p.description, str(p.day or ''), iid))
    return {'ok': True}


@app.delete('/api/items/{iid}')
def delete_item(iid: int, me=Depends(auth)):
    with db() as c:
        owner(item(c, iid)['member'], me)
        paths = [r['path'] for r in c.execute('SELECT path FROM files WHERE item=?', (iid,))]
        c.execute('DELETE FROM items WHERE id=?', (iid,))
    for p in paths:
        remove(p)
    return {'ok': True}


@app.post('/api/items/{iid}/files')
async def upload(iid: int, file: UploadFile = File(...), private: bool = Form(True), me=Depends(auth)):
    with db() as c:
        owner(item(c, iid)['member'], me)
    raw, ext, mime = await checked(file)
    name = re.sub(r'[^\w. -]', '_', Path(file.filename or 'file').name)[:150]
    fid = uuid.uuid4().hex
    with db() as c:
        owner(item(c, iid)['member'], me)
        path = save(me, raw, ext)
        c.execute('INSERT INTO files VALUES(?,?,?,?,?,?)', (fid, iid, name, path, mime, int(private)))
    return {'id': fid}


def file_row(c, fid):
    r = c.execute('SELECT files.*,items.member FROM files JOIN items ON items.id=files.item WHERE files.id=?', (fid,)).fetchone()
    if not r:
        raise HTTPException(404, 'File not found')
    return r


@app.get('/api/files/{fid}')
def download(fid: str, me=Depends(auth)):
    with db() as c:
        r = file_row(c, fid)
        if r['private'] and me != r['member'] and not json.loads(member(c, r['member'])['profile'])['reveal_ids']:
            raise HTTPException(403, 'Private document')
    data = load(r['path'])
    if data is None:
        raise HTTPException(404, 'File is no longer stored on the server')
    return Response(data, media_type=r['mime'], headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(r['name']),
        'X-Content-Type-Options': 'nosniff',
        'Cache-Control': 'private, no-store'})


@app.delete('/api/files/{fid}')
def delete_file(fid: str, me=Depends(auth)):
    with db() as c:
        r = file_row(c, fid)
        owner(r['member'], me)
        c.execute('DELETE FROM files WHERE id=?', (fid,))
    remove(r['path'])
    return {'ok': True}


@app.get('/api/members/{mid}/resume')
def resume(mid: int, include_ids: bool = False, me=Depends(auth)):
    if include_ids:
        owner(mid, me)
    with db() as c:
        r = member(c, mid)
        p = json.loads(r['profile'])
        items = list(c.execute('SELECT * FROM items WHERE member=? ORDER BY day DESC', (mid,)))
    styles = getSampleStyleSheet()
    styles['Normal'].fontSize = 10
    styles['Normal'].leading = 14

    def para(t, style='Normal'):
        return Paragraph(escape(str(t)).replace('\n', '<br/>'), styles[style])

    header = [para(p['full_name'], 'Title'), para(p['department']), para(' | '.join(x for x in [p['email'], p['phone']] if x)), para(p['address'])]
    story = []
    photo_data = load(r['photo'])
    if photo_data:
        im = PDFImage(io.BytesIO(photo_data))
        im._restrictSize(75, 75)
        story.append(Table([[header, im]], colWidths=[410, 85]))
    else:
        story.extend(header)

    def section(title, lines):
        story.append(Spacer(1, 12))
        story.append(para(title, 'Heading2'))
        story.extend(lines or [para('Not provided')])

    section('Summary', [para(p['bio'])] if p['bio'] else [])
    section('Academic details', [para('Roll number: ' + p['roll_no']), para('Register number: ' + p['register_no'])])
    for n, title in enumerate(['Skills & Certificates', 'Competition Achievements', 'Additional Information'], 1):
        lines = []
        for it in items:
            if it['section'] == n:
                lines.extend([para(it['title'] + (' | ' + it['day'] if it['day'] else ''), 'Heading3'), para(it['description'])])
        if n == 3:
            lines.extend(para(x['label'] + ': ' + x['value']) for x in p['custom'])
        section(title, lines)
    if include_ids:
        section('ID details', [para('Aadhaar: ' + p['aadhaar']), para('PAN: ' + p['pan'])])
    out = io.BytesIO()
    SimpleDocTemplate(out, pagesize=A4, leftMargin=48, rightMargin=48, topMargin=42, bottomMargin=42).build(story)
    out.seek(0)
    return StreamingResponse(out, media_type='application/pdf', headers={
        'Content-Disposition': f'attachment; filename="member-{mid}-resume.pdf"',
        'Cache-Control': 'no-store'})


# ===== Messaging, announcements, team works, settings =====
def nm(c, i):
    r = c.execute('SELECT profile FROM members WHERE id=?', (i,)).fetchone()
    return json.loads(r['profile'])['full_name'] if r else 'Member'


class Msg(BaseModel):
    to: int = Field(ge=0, le=6)
    body: str = Field(min_length=1, max_length=2000)


@app.get('/api/messages')
def list_msgs(with_: int = Query(0, alias='with', ge=0, le=6), me=Depends(auth)):
    with db() as c:
        q = ('recipient=0', ()) if with_ == 0 else ('((sender=? AND recipient=?) OR (sender=? AND recipient=?))', (me, with_, with_, me))
        rows = list(c.execute(f'SELECT * FROM messages WHERE {q[0]} ORDER BY id DESC LIMIT 200', q[1]))[::-1]
        return [dict(id=r['id'], name=nm(c, r['sender']), mine=r['sender'] == me, body=r['body'], ts=r['ts']) for r in rows]


@app.post('/api/messages')
def send_msg(m: Msg, me=Depends(auth)):
    if m.to == me:
        raise HTTPException(422, 'Choose someone else')
    with db() as c:
        c.execute('INSERT INTO messages(sender,recipient,body,ts) VALUES(?,?,?,?)', (me, m.to, m.body.strip(), time.time()))
    return {'ok': True}


class Ann(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    body: str = Field(default='', max_length=4000)
    pinned: bool = False


@app.get('/api/announcements')
def list_ann(me=Depends(auth)):
    with db() as c:
        return [dict(id=r['id'], name=nm(c, r['author']), mine=r['author'] == me, title=r['title'], body=r['body'], pinned=bool(r['pinned']), ts=r['ts'])
                for r in c.execute('SELECT * FROM announcements ORDER BY pinned DESC,id DESC LIMIT 100')]


@app.post('/api/announcements')
def add_ann(a: Ann, me=Depends(auth)):
    with db() as c:
        c.execute('INSERT INTO announcements(author,title,body,pinned,ts) VALUES(?,?,?,?,?)', (me, a.title, a.body, int(a.pinned), time.time()))
    return {'ok': True}


@app.delete('/api/announcements/{aid}')
def del_ann(aid: int, me=Depends(auth)):
    with db() as c:
        r = c.execute('SELECT author FROM announcements WHERE id=?', (aid,)).fetchone()
        if not r:
            raise HTTPException(404, 'Not found')
        if r['author'] != me:
            raise HTTPException(403, 'Only the author can delete this')
        c.execute('DELETE FROM announcements WHERE id=?', (aid,))
    return {'ok': True}


class Work(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=4000)
    assignee: int = Field(default=0, ge=0, le=6)
    status: str = Field(default='pending', pattern='^(pending|ongoing|completed)$')
    due: date | None = None


class Status(BaseModel):
    status: str = Field(pattern='^(pending|ongoing|completed)$')


@app.get('/api/works')
def list_works(me=Depends(auth)):
    with db() as c:
        return [dict(r) for r in c.execute('SELECT id,title,description,assignee,creator,status,due FROM works ORDER BY id DESC LIMIT 300')]


@app.post('/api/works')
def add_work(w: Work, me=Depends(auth)):
    with db() as c:
        c.execute('INSERT INTO works(title,description,assignee,creator,status,due,ts) VALUES(?,?,?,?,?,?,?)',
                  (w.title, w.description, w.assignee, me, w.status, str(w.due or ''), time.time()))
    return {'ok': True}


@app.put('/api/works/{wid}/status')
def work_status(wid: int, s: Status, me=Depends(auth)):
    with db() as c:
        r = c.execute('SELECT * FROM works WHERE id=?', (wid,)).fetchone()
        if not r:
            raise HTTPException(404, 'Not found')
        if me not in (r['creator'], r['assignee']) and r['assignee'] != 0:
            raise HTTPException(403, 'Only the creator or assignee can update this')
        c.execute('UPDATE works SET status=? WHERE id=?', (s.status, wid))
    return {'ok': True}


@app.delete('/api/works/{wid}')
def del_work(wid: int, me=Depends(auth)):
    with db() as c:
        r = c.execute('SELECT creator FROM works WHERE id=?', (wid,)).fetchone()
        if not r:
            raise HTTPException(404, 'Not found')
        if r['creator'] != me:
            raise HTTPException(403, 'Only the creator can delete this')
        c.execute('DELETE FROM works WHERE id=?', (wid,))
    return {'ok': True}


class CodeChange(BaseModel):
    current: str = Field(max_length=128)
    new: str = Field(min_length=10, max_length=128)


@app.post('/api/settings/code')
def change_code(b: CodeChange, authorization: str = Header(default=''), me=Depends(auth)):
    with db() as c:
        r = member(c, me)
        if not hmac.compare_digest(digest(b.current, r['salt']), r['hash']):
            raise HTTPException(403, 'Current secret word is wrong')
        for o in c.execute('SELECT * FROM members WHERE id!=?', (me,)):
            if hmac.compare_digest(digest(b.new, o['salt']), o['hash']):
                raise HTTPException(422, 'Choose a different secret word')
        salt = secrets.token_hex(16)
        c.execute('UPDATE members SET salt=?,hash=? WHERE id=?', (salt, digest(b.new, salt), me))
        c.execute('DELETE FROM sessions WHERE member=? AND token!=?', (me, token_hash(authorization.removeprefix('Bearer '))))
    return {'ok': True}