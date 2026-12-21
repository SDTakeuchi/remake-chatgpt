"""Chat sessions with file-backed history and SSE responses."""

import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from chat import create_chat_model, stream_chat
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import StreamingResponse
from langchain_core.language_models import BaseChatModel
from schemas import (
    ChatMessage,
    ChatRequest,
    ChatRole,
    SessionDetail,
    SessionSummary,
    SessionTurnRequest,
)
from sessions import SessionConflict, SessionStore

from config import load_config

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
CONFLICT = "別の画面で会話が更新されました。保存済みの履歴を確認してください。"


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.chat_model = create_chat_model(load_config()["llm"])
    default_path = Path(__file__).resolve().parent / "data" / "chat.sqlite3"
    app.state.sessions = SessionStore(
        Path(os.environ.get("CHAT_DB_PATH") or default_path)
    )
    await run_in_threadpool(app.state.sessions.initialize)
    yield


app = FastAPI(title="remake-chatgpt backend", lifespan=lifespan)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["localhost", "127.0.0.1", "backend"],
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000"],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)


async def sse_chat_stream(
    model: BaseChatModel,
    messages: list[ChatMessage],
    save: Callable[[str], Awaitable[None]] | None,
) -> AsyncIterator[str]:
    try:
        yield ": stream start\n\n"
        chunks: list[str] = []
        async for chunk in stream_chat(model, messages):
            if save is not None:
                chunks.append(chunk)
            yield f"data: {json.dumps({'content': chunk})}\n\n"
        if save is not None:
            answer = "".join(chunks)
            if not answer.strip():
                yield f"data: {json.dumps({'error': '応答が空でした。もう一度お試しください。'})}\n\n"
                return
            await save(answer)
        yield "data: [DONE]\n\n"
    except SessionConflict:
        yield f"data: {json.dumps({'error': CONFLICT})}\n\n"
    except Exception as error:  # noqa: BLE001 - The response headers have already been sent.
        logger.warning("Chat stream failed: %s", type(error).__name__)
        detail = str(error)
        if (
            "429" in detail
            or "quota" in detail.lower()
            or "RateLimitError" in type(error).__name__
        ):
            detail = (
                "利用枠（クォータ）を超えています。プラン・請求を確認してください。"
            )
        else:
            detail = "応答を完了できませんでした。もう一度お試しください。"
        yield f"data: {json.dumps({'error': detail})}\n\n"


def stream_response(
    model: BaseChatModel,
    messages: list[ChatMessage],
    save: Callable[[str], Awaitable[None]] | None = None,
) -> StreamingResponse:
    return StreamingResponse(
        sse_chat_stream(model, messages, save),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.post("/chat")
async def chat(request: Request, body: ChatRequest) -> StreamingResponse:
    return stream_response(request.app.state.chat_model, body.messages)


@app.get("/sessions")
def list_sessions(request: Request) -> list[SessionSummary]:
    return request.app.state.sessions.list()


@app.post("/sessions", status_code=201)
def create_session(request: Request) -> SessionSummary:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(status_code=415, detail="application/json required")
    return request.app.state.sessions.create()


@app.get("/sessions/{session_id}")
def get_session(request: Request, session_id: UUID) -> SessionDetail:
    session = request.app.state.sessions.get(str(session_id))
    if session is None:
        raise HTTPException(status_code=404, detail="会話が見つかりません。")
    return session


@app.post("/sessions/{session_id}/messages")
async def add_turn(
    request: Request, session_id: UUID, body: SessionTurnRequest
) -> StreamingResponse:
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="メッセージを入力してください。")
    store: SessionStore = request.app.state.sessions
    session = await run_in_threadpool(store.get, str(session_id))
    if session is None:
        raise HTTPException(status_code=404, detail="会話が見つかりません。")
    if session.version != body.expected_version:
        raise HTTPException(status_code=409, detail=CONFLICT)

    async def save(answer: str) -> None:
        await run_in_threadpool(
            store.append_turn, session.id, session.version, content, answer
        )

    messages = [*session.messages, ChatMessage(role=ChatRole.USER, content=content)]
    return stream_response(request.app.state.chat_model, messages, save)
