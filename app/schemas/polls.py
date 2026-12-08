from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field, field_validator


class PollCreateRequest(BaseModel):
    question: str = Field(..., min_length=5, max_length=255, description="Poll question")
    options: List[str] = Field(..., min_length=2, max_length=10, description="List of 2 to 10 distinct options")

    @field_validator("question")
    @classmethod
    def validate_question(cls, v: str) -> str:
        stripped = v.strip()
        if len(stripped) < 5:
            raise ValueError("Question must be at least 5 non-whitespace characters.")
        return stripped

    @field_validator("options")
    @classmethod
    def validate_options(cls, v: List[str]) -> List[str]:
        cleaned = [opt.strip() for opt in v if opt and opt.strip()]
        if len(cleaned) < 2:
            raise ValueError("Poll must have at least two distinct, non-empty options.")
        if len(cleaned) > 10:
            raise ValueError("Poll cannot have more than 10 options.")

        # Check distinctness case-insensitively
        seen = set()
        unique = []
        for opt in cleaned:
            lowered = opt.lower()
            if lowered in seen:
                continue
            seen.add(lowered)
            unique.append(opt)

        if len(unique) < 2:
            raise ValueError("Poll options must be distinct.")
        return unique


class PollVoteRequest(BaseModel):
    option_id: int = Field(..., description="Selected option ID")


class PollOptionResponse(BaseModel):
    id: int
    poll_id: int
    option_text: str
    display_order: int
    vote_count: int


class PollResponse(BaseModel):
    id: int
    room_id: int
    creator_id: int
    creator_username: str
    question: str
    is_closed: bool
    created_at: datetime
    closed_at: Optional[datetime] = None
    total_votes: int
    options: List[PollOptionResponse]
    user_voted_option_id: Optional[int] = None
