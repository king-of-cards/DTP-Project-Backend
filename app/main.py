"""The starting point. Run with:  uvicorn app.main:app --reload --port 8001"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from sqlalchemy import text

from app import config
from app.database import engine
from app.routers import auth, checks, dashboard, jobs, users
from app.services.timing import TimingMiddleware

app = FastAPI(title="Card Content Checker API", version="1.0.0")

# Let the Next.js frontend (a different address) call this API from the browser.
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.FRONTEND_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
# Compress bigger responses (long job lists), so they reach the browser faster.
app.add_middleware(GZipMiddleware, minimum_size=1000)
# Outermost, so its time includes everything: logs "GET /api/jobs 200 85ms db=5q/60ms".
app.add_middleware(TimingMiddleware)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(jobs.router)
app.include_router(checks.router)
app.include_router(dashboard.router)


@app.get("/health", tags=["health"])
def health():
    """Quick check that the server and the database are both alive."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
