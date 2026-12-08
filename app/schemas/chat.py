from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


class AttachmentItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    media_type: str
    content_type: str
    original_filename: str
    file_size: int
    width: Optional[int] = None
    height: Optional[int] = None
    duration_seconds: Optional[float] = None
    url: str
    download_url: str
    thumbnail_url: Optional[str] = None


class MessageReactionItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    emoji: str
    count: int
    user_reacted: bool = False
    user_ids: List[int] = Field(default_factory=list)


class ChatMessageItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_id: int
    user_id: int
    username: str
    avatar: str
    content: str
    created_at: datetime
    attachments: List[AttachmentItem] = Field(default_factory=list)
    reactions: List[MessageReactionItem] = Field(default_factory=list)


class MessageHistoryResponse(BaseModel):
    room_id: int
    count: int
    messages: List[ChatMessageItem]


class SendMessagePayload(BaseModel):
    content: Optional[str] = Field("", max_length=1000)
    attachment_ids: Optional[List[int]] = Field(default_factory=list)


class MessageReactionRequest(BaseModel):
    emoji: str = Field(..., min_length=1, max_length=16)


class MessageReactionResponse(BaseModel):
    message_id: int
    reactions: List[MessageReactionItem]
