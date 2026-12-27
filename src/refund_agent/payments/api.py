from typing import Annotated

from fastapi import Depends, FastAPI
from sqlalchemy import Engine, text

from refund_agent.db import get_engine

app = FastAPI(title="Mock payments")

EngineDep = Annotated[Engine, Depends(get_engine, scope="lifespan")]


@app.get("/health")
def health(engine: EngineDep) -> dict[str, str]:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}
