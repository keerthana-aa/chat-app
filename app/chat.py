import hashlib
import os
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from groq import APIConnectionError, Groq, InternalServerError, RateLimitError
from pydantic import BaseModel
from sqlalchemy import Column, DateTime, Integer, String
from sqlalchemy.orm import Session
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from app.database import Base, SessionLocal, engine, get_db
from app.main import get_llm_history, verify_api_key
from app.models import ChatSession, Message

MODEL = "openai/gpt-oss-20b"
INPUT_PRICE = 0.075 / 1_000_000    # USD per token
OUTPUT_PRICE = 0.30 / 1_000_000
LIMIT = 20                         # messages per API key per hour

client = Groq(api_key=os.getenv("GROQ_API_KEY"), max_retries=0)
router = APIRouter(dependencies=[Depends(verify_api_key)])


class RateLog(Base):
    __tablename__ = "rate_log"
    id = Column(Integer, primary_key=True)
    key_hash = Column(String, index=True, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)


RateLog.__table__.create(bind=engine, checkfirst=True)


class UsageLog(Base):
    __tablename__ = "usage_log"
    id = Column(Integer, primary_key=True)
    key_hash = Column(String, index=True, nullable=False)
    input_tokens = Column(Integer, nullable=False)
    output_tokens = Column(Integer, nullable=False)


UsageLog.__table__.create(bind=engine, checkfirst=True)


def hash_key(api_key: str):
    return hashlib.sha256(api_key.encode()).hexdigest()


class ChatRequest(BaseModel):
    message: str


def check_rate_limit(db: Session, api_key: str):
    key_hash = hash_key(api_key)
    now = datetime.now(timezone.utc)
    recent = db.query(RateLog).filter(
        RateLog.key_hash == key_hash,
        RateLog.created_at > now - timedelta(hours=1),
    ).order_by(RateLog.created_at)

    if recent.count() >= LIMIT:
        wait = recent.first().created_at + timedelta(hours=1) - now
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded",
            headers={"Retry-After": str(int(wait.total_seconds()) + 1)},
        )
    db.add(RateLog(key_hash=key_hash, created_at=now))


@retry(
    retry=retry_if_exception_type(
        (APIConnectionError, RateLimitError, InternalServerError)
    ),
    stop=stop_after_attempt(3),
    wait=wait_exponential(min=1, max=8),
    reraise=True,
)
def start_stream(history):
    return client.chat.completions.create(model=MODEL, messages=history, stream=True)


def find_session(db: Session, session_id: str):
    if not db.query(ChatSession).filter(ChatSession.id == session_id).first():
        raise HTTPException(status_code=404, detail="Session not found")


@router.post("/sessions/{session_id}/chat")
def chat(
    session_id: str,
    body: ChatRequest,
    x_api_key: str = Header(...),
    db: Session = Depends(get_db),
):
    find_session(db, session_id)
    check_rate_limit(db, x_api_key)

    user_msg = Message(
        session_id=session_id,
        role="user",
        content=body.message,
        tokens=0,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user_msg)
    db.commit()
    user_id = user_msg.id
    history = get_llm_history(db, session_id)

    def generate():
        answer, usage = "", None
        try:
            for chunk in start_stream(history):
                if chunk.choices and chunk.choices[0].delta.content:
                    text = chunk.choices[0].delta.content
                    answer += text
                    yield text
                x_groq = getattr(chunk, "x_groq", None)
                usage = (
                    getattr(chunk, "usage", None)
                    or getattr(x_groq, "usage", None)
                    or usage
                )
        except Exception as error:
            print("LLM error:", error)
            yield "Sorry, the AI service is busy. Please try again."
            return

        with SessionLocal() as save_db:
            if usage:
                save_db.add(UsageLog(
                    key_hash=hash_key(x_api_key),
                    input_tokens=usage.prompt_tokens,
                    output_tokens=usage.completion_tokens,
                ))
                save_db.query(Message).filter(Message.id == user_id).update(
                    {"tokens": usage.prompt_tokens}
                )
            save_db.add(Message(
                session_id=session_id,
                role="assistant",
                content=answer,
                tokens=usage.completion_tokens if usage else 0,
                created_at=datetime.now(timezone.utc),
            ))
            save_db.commit()

    return StreamingResponse(generate(), media_type="text/plain")


@router.get("/sessions/{session_id}/usage")
def session_usage(session_id: str, db: Session = Depends(get_db)):
    find_session(db, session_id)
    messages = db.query(Message).filter(Message.session_id == session_id).all()
    input_tokens = sum(m.tokens or 0 for m in messages if m.role == "user")
    output_tokens = sum(m.tokens or 0 for m in messages if m.role == "assistant")
    cost = input_tokens * INPUT_PRICE + output_tokens * OUTPUT_PRICE
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": round(cost, 6),
    }


@router.get("/usage")
def key_usage(x_api_key: str = Header(...), db: Session = Depends(get_db)):
    rows = db.query(UsageLog).filter(
        UsageLog.key_hash == hash_key(x_api_key)
    ).all()
    input_tokens = sum(r.input_tokens for r in rows)
    output_tokens = sum(r.output_tokens for r in rows)
    cost = input_tokens * INPUT_PRICE + output_tokens * OUTPUT_PRICE
    return {
        "requests": len(rows),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": round(cost, 6),
    }