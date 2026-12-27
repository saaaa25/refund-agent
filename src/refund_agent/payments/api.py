from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException
from sqlalchemy import Engine, text

from refund_agent.db import get_engine
from refund_agent.payments.refunds import RefundRejected, RefundRequest, RefundResult, execute_refund

app = FastAPI(title="Mock payments")

EngineDep = Annotated[Engine, Depends(get_engine, scope="lifespan")]
IdempotencyKey = Annotated[str, Header(min_length=1, max_length=255)]


@app.get("/health")
def health(engine: EngineDep) -> dict[str, str]:
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.post("/refunds")
def create_refund(request: RefundRequest, idempotency_key: IdempotencyKey, engine: EngineDep) -> RefundResult:
    try:
        # Leaving the block commits; an exception rolls everything back.
        with engine.begin() as conn:
            return execute_refund(conn, idempotency_key, request)
    except RefundRejected as error:
        status = 404 if error.code == "unknown_order" else 409
        raise HTTPException(status, detail={"code": error.code}) from error
