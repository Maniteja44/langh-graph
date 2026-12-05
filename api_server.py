#!/usr/bin/env python3
"""FastAPI web service for the Research & Planning Agent."""

import json
import os
import secrets
import sys
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from pydantic import BaseModel

# Load env
load_dotenv()

# Add src to path
sys.path.insert(0, str(Path(__file__).parent))

from src.State import ResearchState
from src.main import run_research
from src.graph import create_research_graph
from src.remo import router as remo_router

app = FastAPI(
    title="Research & Planning Agent API",
    description="Domain-independent AI research agent using LangGraph",
    version="1.0.0"
)

class ResearchRequest(BaseModel):
    """Request model for research queries."""
    question: str
    output_citations: bool = True


class ResearchResponse(BaseModel):
    """Response model for research results."""
    question: str
    completed: bool
    steps_count: int
    steps_completed: int
    report: dict = None
    duration_seconds: float = None


@app.post("/research", response_model=ResearchResponse)
async def research_endpoint(request: ResearchRequest):
    """Run a research query and return results."""
    import time
    start = time.time()

    try:
        result = run_research(request.question)
        result["duration_seconds"] = round(time.time() - start, 2)
        return ResearchResponse(**result)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/")
async def root():
    """Serve the Remo web application."""
    return FileResponse(Path(__file__).parent / "web" / "index.html")


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "healthy", "tavily_key_available": bool(os.getenv("TAVILY_API_KEY"))}


app.include_router(remo_router)
app.mount("/assets", StaticFiles(directory=Path(__file__).parent / "web" / "assets"), name="assets")
app.add_middleware(
    SessionMiddleware,
    secret_key=os.getenv("APP_SECRET_KEY") or secrets.token_urlsafe(32),
    session_cookie="remo_session",
    max_age=8 * 60 * 60,
    same_site="lax",
    https_only=os.getenv("COOKIE_SECURE", "true").lower() == "true",
)


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' data:; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'"
    )
    return response


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)