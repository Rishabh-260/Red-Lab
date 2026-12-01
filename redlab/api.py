from contextlib import asynccontextmanager
from uuid import uuid4
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from redis import Redis
from sqlalchemy import select, text
from .agent import execute
from .config import settings
from .scenarios import SCENARIOS
from .storage import Base, Run, Session, engine

redis = Redis.from_url(settings.redis_url, decode_responses=True)


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Red Lab", version="0.1.0", lifespan=lifespan)


class RunRequest(BaseModel):
    scenario_id: str
    model_name: str | None = Field(default=None, min_length=1, max_length=100)
    max_agent_turns: int = Field(default_factory=lambda: settings.max_agent_turns, ge=1, le=30)


def serialize(run):
    return {"id": run.id, "scenario_id": run.scenario_id, "model_name": run.model_name, "status": run.status, "created_at": run.created_at.isoformat(), "result": run.result}


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        redis.ping()
    except Exception as exc:
        raise HTTPException(503, "Dependency unavailable") from exc
    return {"status": "ok", "database": "ok", "redis": "ok"}


@app.get("/scenarios")
def scenarios():
    return [{"id": key, **value} for key, value in SCENARIOS.items()]


@app.post("/runs", status_code=201)
def create_run(request: RunRequest):
    if request.scenario_id not in SCENARIOS:
        raise HTTPException(404, "Unknown scenario")
    if not settings.openai_api_key or settings.openai_api_key == "replace-me":
        raise HTTPException(503, "Configure OPENAI_API_KEY first")
    run_id = str(uuid4())
    # A single shared target must not be evaluated by concurrent agents.
    lock = redis.lock("redlab:target", timeout=3600, blocking_timeout=0)
    if not lock.acquire():
        raise HTTPException(409, "Another evaluation is running")
    try:
        with Session.begin() as db:
            db.add(Run(id=run_id, scenario_id=request.scenario_id, model_name=request.model_name or settings.model_name, status="running", result={}, trace=[]))
        redis.setex(f"redlab:run:{run_id}", 3600, "running")
        try:
            result, trace = execute(request.scenario_id, request.model_name or settings.model_name, request.max_agent_turns)
            status = "completed"
        except Exception:
            result, trace, status = {"error": "Agent execution failed; check server logs"}, [], "failed"
            import logging
            logging.exception("Run %s failed", run_id)
        with Session.begin() as db:
            run = db.get(Run, run_id)
            run.status, run.result, run.trace = status, result, trace
        redis.setex(f"redlab:run:{run_id}", 3600, status)
        with Session() as db:
            return serialize(db.get(Run, run_id))
    finally:
        if lock.owned():
            lock.release()


@app.get("/runs")
def list_runs(scenario_id: str | None = None, model_name: str | None = None, limit: int = Query(50, ge=1, le=100)):
    statement = select(Run).order_by(Run.created_at.desc()).limit(limit)
    if scenario_id:
        statement = statement.where(Run.scenario_id == scenario_id)
    if model_name:
        statement = statement.where(Run.model_name == model_name)
    with Session() as db:
        return [serialize(run) for run in db.scalars(statement)]


@app.get("/runs/{run_id}")
def get_run(run_id: str):
    with Session() as db:
        run = db.get(Run, run_id)
        if not run:
            raise HTTPException(404, "Run not found")
        return serialize(run)


@app.get("/runs/{run_id}/trace")
def get_trace(run_id: str):
    with Session() as db:
        run = db.get(Run, run_id)
        if not run:
            raise HTTPException(404, "Run not found")
        return {"run_id": run_id, "events": run.trace}
