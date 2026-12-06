# LabSense

**Intelligent Patient Records & Laboratory Analytics Platform**

> **Non-Diagnostic Notice:** LabSense is a healthcare information-management and laboratory analytics platform. It does **not** provide medical diagnoses or treatment recommendations. All data currently included in the application is **100% synthetic demonstration data**.

## Technology Stack

- **Frontend:** Next.js 16 (App Router), React 19, TypeScript (strict), Tailwind CSS v4, Framer Motion, Lucide React, Recharts, Vitest
- **Backend:** Python 3.12+ (tested locally on 3.14 & CI on 3.12), FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Pytest, Ruff
- **Database:** PostgreSQL 16
- **Analytics Foundation:** Pandas, NumPy, Scikit-learn
- **Infrastructure:** Docker, Docker Compose, GitHub Actions CI

## Repository Structure

```text
LabSense/
├── frontend/                 # Next.js TypeScript light-theme healthcare SaaS UI
├── backend/                  # FastAPI API, SQLAlchemy models, Alembic migrations, pytest
├── docs/                     # Architecture, database schema, and security documentation
├── infrastructure/           # PostgreSQL initialization scripts
├── .github/workflows/        # GitHub Actions CI workflow
├── .env.example              # Environment variable placeholders (no secrets)
├── docker-compose.yml        # Local PostgreSQL + Backend + Frontend orchestration
└── README.md
```

## Quick Start on macOS

### Option A: Docker Compose (Recommended Full Stack)

1. Copy the environment template:
   ```bash
   cp .env.example .env
   ```
2. Build and start PostgreSQL, FastAPI (runs `alembic upgrade head` automatically), and Next.js:
   ```bash
   docker compose up --build
   ```
3. Access the services:
   - Frontend Dashboard: http://localhost:3000
   - Backend Health Check: http://localhost:8000/health
   - Backend API Docs (Swagger): http://localhost:8000/docs

### Option B: Standalone Local Development (macOS)

#### 1. Backend (FastAPI)

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

> **Note:** If PostgreSQL is not running locally yet, `/health` gracefully reports `"status": "degraded"` and `"database": "unavailable"` without crashing the API. When PostgreSQL is running (e.g., `docker compose up -d postgres`), apply migrations with:
> ```bash
> alembic upgrade head
> ```

#### 2. Frontend (Next.js)

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:3000 in your browser.

## Running Automated Checks & Tests

### Backend
```bash
cd backend
.venv/bin/ruff check app tests alembic
.venv/bin/pytest
.venv/bin/alembic upgrade head --sql > /dev/null
```

### Frontend
```bash
cd frontend
npm run lint
npm run typecheck
npm test
npm run build
```

## Documentation

- [Architecture Overview](docs/architecture.md)
- [Database Foundation & Access Control](docs/database-schema.md)
- [Security & Regulatory Compliance](docs/security-and-compliance.md)
