from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ai.analyst import stream_answer
from ai.assistant import answer
from api.schemas import AssistantRequest
from core import scenarios
from database.models import User
from database.session import SessionLocal, get_db
from security.dependencies import get_current_user
from security.middleware import limiter


router = APIRouter(tags=["assistant"])


@router.post("/multi-agent")
@limiter.limit("20/minute")
def multi_agent(
    request: Request,
    payload: AssistantRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    Ask the supply-chain assistant a question. company_id comes from
    the token, never from the request body.
    """

    return {
        "company_id": current_user.company_id,
        "query": payload.query,
        "result": answer(db, current_user.company_id, payload.query, viewer=scenarios.viewer_of(current_user)),
    }


@router.post("/multi-agent/stream")
@limiter.limit("20/minute")
def multi_agent_stream(
    request: Request,
    payload: AssistantRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """
    The same question, answered as server-sent events (text/event-stream):
    meta, then delta events with the LLM text as it arrives (not yet
    verified), tool events, and a final answer event whose result is the
    same as POST /multi-agent. The final answer REPLACES the streamed text
    (it is the deterministic answer when the number check fails).

    The AI quota (402) and read-only mode are checked before the stream starts.
    """

    events = stream_answer(db, current_user.company_id, payload.query, SessionLocal, scenarios.viewer_of(current_user))

    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
