# SIX — Private team portal
Exactly six equal members. React/Vite/Tailwind, FastAPI, SQLite and local file storage. No admin account.

## Local setup (Windows PowerShell)
Install Python 3.11+ and Node.js 20+ first. Extract the ZIP, open the project folder in VS Code, and open two terminals.

Backend terminal:
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
Copy-Item .env.example .env
```
Edit `.env` to replace the six sample codes with distinct strong random secrets (no commas). Then start:
```powershell
.\.venv\Scripts\python -m uvicorn main:app --port 8000
```
Frontend terminal:
```powershell
cd frontend
npm install
npm run dev
```
Open http://localhost:5173. After initial installation, only the final start command in each terminal is needed. On macOS/Linux use `python3 -m venv .venv`, `.venv/bin/python` and `cp .env.example .env` instead.

## Seed and access
The backend automatically seeds six profiles on first startup. Alternatively run `python seed.py` using the virtual environment. Sample codes in `.env.example` correspond to members 1–6 in order: Doraemon, Shinchan, Harry Potter, Scooby-Doo, Pokémon, Ben 10. Sample names are placeholders. To rotate codes, stop the server, edit `.env`, run `python seed.py --reset-codes` using the virtual environment and restart. Existing profiles and files remain; sessions are revoked. Codes are scrypt-hashed with individual salts; sessions are random opaque bearer tokens, hashed in SQLite and valid for 24 hours. Five failed attempts per IP trigger a 15-minute lockout.

## Using the portal
Sign in with your own code. Open any member card. Edit your own profile, upload a photo, add custom fields and create items in the three sections. Save an item before attaching files. Uploads default to private; uncheck private for ordinary shared certificates. Keep ID documents private. The profile reveal toggle shares both ID numbers and all private attachments with the other five members. Resume export omits ID numbers unless the owner explicitly checks the option. Never put ID numbers into bio, custom fields or item descriptions, which are shared text. File downloads require authentication and owner checks are enforced server-side for all mutations.

## Themes
Theme order is defined in `backend/main.py` (`THEMES`), with matching `.theme1` through `.theme6` CSS variables and original decorative motifs in `frontend/src`. Change CSS variables, fonts, motifs and gradients to replace a theme. For existing databases, theme labels can be changed via a local SQLite migration; keep exactly six rows. No character artwork is included.

## Deployment and data protection
Run `npm run build` to produce `frontend/dist`. Serve it behind an HTTPS reverse proxy that forwards `/api` to FastAPI, or set `VITE_API_URL` before building and configure `FRONTEND_ORIGINS` on the backend. Persist `backend/portal.sqlite3` and `backend/uploads` on a private volume; never expose uploads as a static directory. Back up both together with the server stopped. Set restrictive filesystem permissions, disk encryption, HTTPS, request body limits (e.g. 12 MB), and proxy-level rate limits before exposing to the internet. The app does not encrypt ID fields at rest; do not use real Aadhaar/PAN data without appropriate consent, legal review and additional protection. PDF uploads are validated but not malware-scanned; add scanning for deployment. Session storage is browser-tab scoped. The default IP limiter may group users behind a shared proxy. Use a trusted proxy configuration if deploying. Built-in PDF fonts support common Latin text; other scripts require an embedded suitable font. File icons are used rather than inline PDF rendering. No external image assets are required.

## Structure
`backend/main.py` API, authorization, storage, PDF generation; `backend/seed.py` seed/rotation; `frontend/src/main.jsx` pages and interactions; `frontend/src/style.css` theme and responsive styles. Runtime data is created on startup and excluded from source control.
