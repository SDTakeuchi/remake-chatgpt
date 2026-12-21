"""API リクエスト/レスポンスの Pydantic スキーマ（型とバリデーション）。"""

from enum import Enum
from typing import Annotated, TypeAlias
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints

SessionID: TypeAlias = (
    Annotated[str, StringConstraints(pattern=r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")] | UUID
)


class ChatRole(str, Enum):
    """チャットメッセージの役割（OpenAI Chat API 互換）。"""

    USER = "user"
    ASSISTANT = "assistant"


class ChatMessage(BaseModel):
    """1件のチャットメッセージ（OpenAI Chat API 互換）。"""

    role: ChatRole = Field(..., description="送信者")
    content: str = Field(..., min_length=0, description="メッセージ本文")


class ChatRequest(BaseModel):
    """POST /chat のリクエストボディ。"""

    messages: list[ChatMessage] = Field(
        ...,
        min_length=1,
        description="会話履歴（時系列）。最後がユーザー発言である想定。",
    )


class SessionTurnRequest(BaseModel):
    content: str = Field(min_length=1, max_length=16_000)
    expected_version: int = Field(ge=0)


class SessionSummary(BaseModel):
    id: str
    title: str
    version: int
    created_at: str
    updated_at: str


class SessionDetail(SessionSummary):
    messages: list[ChatMessage]
