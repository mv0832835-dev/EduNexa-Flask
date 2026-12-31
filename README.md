# EduNexa — Smart Institution Management System

> **Education for Next Generation**  
> AI-powered, mobile-first Smart Campus Management Platform tailored for Polytechnic Colleges in Andhra Pradesh, India.

---

## ✨ Key Features

- **Role-Based Access Control (5 Roles):** Super Admin, College Admin, HOD, Faculty, and Student — each with separate dashboards, strict permission enforcement, and student data privacy isolation.
- **Premium Education SaaS UI:** Navy blue & royal blue palette, selective glassmorphism cards, dark/light mode toggle, custom geometric **EduNexa E** logo, responsive sidebar, mobile bottom navigation bar, and Chart.js interactive analytics.
- **AI Face Recognition Attendance:** OpenCV Haar Cascade + LBPH backend with:
  - Mandatory informed consent before enrollment
  - Encrypted-at-rest biometric vaults (`database/biometrics/`, HMAC-SHA256 authenticated stream encryption — never exposed in `static/`)
  - Confidence scores & manual verification requirement for uncertain matches
  - Instant consent withdrawal & permanent deletion workflow
  - Full manual roll-call fallback & **offline attendance buffering/sync** (`localStorage` + idempotent `client_sync_id` server replay protection)
- **Complete Institution Modules:** Student CRUD + Excel/CSV import, Faculty & workload tracking, Departments/Semesters/Subjects, Period-wise Attendance + Shortage List (<75% configurable) + Audit Trail, Academic Exams/Marks/Auto-Grades, **AP SBTET Compliance Reporting** (configurable templates with official format disclaimer), **7-Period Weekly Timetable** with Faculty & Room conflict detection, Notices & In-App Notifications, Grievances (including Bonafide, Lab Fault & Anonymous Feedback), Global Search, Backups/Restore, and Activity Logs.
- **Reports & Exports:** One-click downloadable **PDF** (ReportLab), **Excel** (OpenPyXL), and **CSV** reports across 8 modules.
- **Normalized Relational Database:** 19 tables with primary keys, foreign keys, indexes, and unique constraints supporting **SQLite** (development) and **PostgreSQL** (`DATABASE_URL`, production).

---

## 🔑 Demo Login Accounts

| Role | Username | Password |
|---|---|---|
| **Super Admin** | `superadmin` | `SuperAdmin@123` |
| **College Admin** | `admin` | `Admin@123` |
| **HOD (AI & ML)** | `hod_ai` | `Hod@123` |
| **Faculty (AI & ML)** | `faculty` | `Faculty@123` |
| **Student (25001-AI-001)** | `student` | `Student@123` |

> **Security Note:** Change all default passwords and set strong `EDUNEXA_SECRET_KEY` and `EDUNEXA_BIOMETRIC_KEY` environment variables (and `EDUNEXA_DEMO_HINTS=0`) before any real campus deployment.

---

## 🖥️ Installation & Setup on Windows 10 / 11

1. **Install Python 3.11+** from https://www.python.org/downloads/ (check **"Add Python to PATH"**).
2. Open **PowerShell** or **Command Prompt** inside the `edunexa` folder:
   ```powershell
   cd C:\Users\HP\.gemini\antigravity\scratch\edunexa
   py -m venv .venv
   .venv\Scripts\activate
   python -m pip install --upgrade pip
   python -m pip install -r requirements.txt
   ```
3. *(Optional)* Configure environment variables:
   ```powershell
   copy .env.example .env
   ```
   Edit `.env` to customize `EDUNEXA_SECRET_KEY`, `EDUNEXA_BIOMETRIC_KEY`, or `DATABASE_URL`.
4. **Run EduNexa:**
   ```powershell
   python app.py
   ```
   The normalized SQLite database (`database/edunexa.db`) is created and seeded automatically on first launch.
5. Open your browser at **http://127.0.0.1:5000**

---

## 🧪 Run Automated Tests

```powershell
python tests/test_edunexa.py
```

The test suite verifies CSRF protection, all 5 role logins, student privacy isolation, CRUD, marks auto-calculation, timetable faculty/room conflict detection, offline sync deduplication, PDF/Excel/CSV report generation, OpenCV Haar+LBPH status, biometric encryption, and consent enforcement.

---

## 🚀 Production Deployment Checklist (HTTPS & PostgreSQL)

1. Install optional production packages:
   ```powershell
   pip install psycopg[binary] argon2-cffi waitress
   ```
   *(On Linux, use `gunicorn` instead of `waitress`.)*
2. Set environment variables in `.env`:
   - `EDUNEXA_SECRET_KEY=<64-char random secret>`
   - `EDUNEXA_BIOMETRIC_KEY=<separate 64-char random secret>`
   - `EDUNEXA_HTTPS=1` (enables `Secure` session cookies)
   - `EDUNEXA_DEMO_HINTS=0` (hides quick-fill demo credentials)
   - `DATABASE_URL=postgresql://edunexa:strong_password@localhost:5432/edunexa`
3. Serve behind **Nginx / Caddy / IIS** with a valid TLS/SSL certificate (HTTPS is also required by browsers for webcam access on non-localhost origins).
4. **Password Hashing:** Uses memory-hard `scrypt` built into Werkzeug by default, and automatically upgrades to **Argon2** when `argon2-cffi` is installed.

---

## ⚠️ Compliance & Privacy Notice

- **AP SBTET Module:** Provides configurable institutional reporting templates aligned with AP Polytechnic diploma workflows. It does **not** claim official AP SBTET certification or automatic portal submission unless an authorized institutional integration exists. Always verify exported formats against current official requirements.
- **Biometric Attendance:** AI face recognition is strictly opt-in, requires explicit consent, stores encrypted templates outside `static/`, requires manual verification for uncertain matches, supports deletion/revocation, and always provides manual attendance as an alternative.

---

## 📁 Project Structure

```text
edunexa/
├── app.py                  # Flask application factory & security middleware
├── config.py               # Dev/Prod configuration (SQLite & PostgreSQL)
├── requirements.txt        # Python dependencies
├── .env.example            # Production environment variable template
├── models/db.py            # 19-table normalized schema & AP Polytechnic seed data
├── routes/                 # Modular Flask blueprints (14 modules)
├── services/               # Auth/RBAC/CSRF, Attendance, Backups, PDF/Excel/CSV
├── ai_engine/              # OpenCV Haar + LBPH encrypted biometric service
├── templates/              # Responsive Bootstrap 5 SaaS templates
├── static/                 # CSS theme system, JS helpers, Charts, AI Camera, SVG logos
├── database/               # SQLite DB, backups/, encrypted biometrics/
├── reports/                # Runtime report workspace
└── tests/test_edunexa.py   # Automated end-to-end test suite
```
