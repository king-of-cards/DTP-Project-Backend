# Card Content Checker API

Backend for KOC's Card Content Checker: the last proof check before a card goes to print.
FastAPI + MySQL (AWS RDS, database `card_content_checker`).

## Run it (WSL)

```bash
cd ~/projects/card-content-checker-api
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env          # then fill in DB_HOST, DB_PASSWORD, SECRET_KEY
python -m scripts.create_admin --email rahul@kingofcards.in --name Rahul

uvicorn app.main:app --reload --port 8001
```

- Health check: http://127.0.0.1:8001/health
- Try every endpoint: http://127.0.0.1:8001/docs

## Folder map

```
app/
  main.py          starts the app, connects all routers
  config.py        reads .env
  database.py      connection to RDS
  models.py        the 3 tables as Python classes
  schemas.py       what goes in and out of the API (camelCase JSON)
  security.py      password hashing + login tokens
  deps.py          "who is logged in?" and "is this an admin?"
  routers/
    auth.py        login, me, change password
    users.py       admin: add / edit / deactivate operators, reset passwords
    jobs.py        create, list, assign, approve, delete jobs
    checks.py      upload a card image, run the check, read results
    dashboard.py   done vs pending counts, per operator, today
  services/
    checker.py     the proofreading engine: Gemini reads the card and finds mistakes (CHECKER_MODE=ai),
                   or a fixed sample result (CHECKER_MODE=sample). No PaddleOCR.
    storage.py     saves card files: JPG, PNG or PDF (local folder now, S3 at deploy)
    views.py       turns database rows into API responses
scripts/create_admin.py   create Rahul's admin login
sql/schema.sql            the database tables (already created on RDS)
```

## Endpoints

| Method | Path | Who |
|---|---|---|
| POST | /api/auth/login | anyone |
| GET | /api/auth/me | logged in |
| POST | /api/auth/change-password | logged in |
| GET / POST | /api/users | admin |
| PATCH | /api/users/{id} | admin (rename, change role, deactivate) |
| POST | /api/users/{id}/reset-password | admin |
| GET / POST | /api/jobs | admin: all / anyone. Operator: own only |
| GET / PATCH | /api/jobs/{id} | admin, or the assigned operator |
| DELETE | /api/jobs/{id} | admin |
| POST | /api/jobs/{id}/checks | admin, or the assigned operator (upload image or PDF) |
| GET | /api/jobs/{id}/checks/latest | admin, or the assigned operator |
| GET | /api/checks/{id} | admin, or the assigned operator |
| PATCH | /api/checks/{id}/ignored | admin, or the assigned operator |
| GET | /api/checks/{id}/image?sig=… | anyone with the signed link (from imageUrl / thumbUrl) |
| GET | /api/dashboard | logged in (admin sees everyone) |
