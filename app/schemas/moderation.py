from datetime import datetime
from typing import Optional, List
from pydantic import BaseModel, Field, field_validator
from app.models.moderation import ReportReason, ReportStatus, RestrictionType, AppealStatus


class ReportCreateRequest(BaseModel):
    room_id: Optional[int] = Field(None, description="Room ID (if not provided in route path)")
    reported_user_id: int = Field(..., description="Target user ID to report")
    message_id: Optional[int] = Field(None, description="Optional offending message ID")
    reason_category: ReportReason = Field(..., description="Report reason category")
    explanation: Optional[str] = Field(None, max_length=500, description="Optional reporter explanation")

    @field_validator("reason_category", mode="before")
    @classmethod
    def map_reason_category(cls, v: str) -> str:
        if isinstance(v, str):
            v_upper = v.upper().strip()
            synonyms = {
                "OFFENSIVE_CONTENT": "ABUSIVE_LANGUAGE",
                "MISINFORMATION": "COMMUNITY_VIOLATION",
                "OTHER": "COMMUNITY_VIOLATION",
            }
            return synonyms.get(v_upper, v_upper)
        return v

    @field_validator("explanation")
    @classmethod
    def clean_explanation(cls, v: Optional[str]) -> Optional[str]:
        if v:
            stripped = v.strip()
            return stripped if stripped else None
        return None


class ReportResponse(BaseModel):
    id: int
    room_id: int
    reported_user_id: int
    reported_username: Optional[str] = None
    message_id: Optional[int] = None
    reason_category: str
    explanation: Optional[str] = None
    status: str
    evidence_context: Optional[str] = None
    created_at: datetime


class ModeratorReportDetailResponse(ReportResponse):
    reporter_id: int
    reporter_username: Optional[str] = None


class ReportReviewRequest(BaseModel):
    action: str = Field(..., description="'DISMISS', 'RESOLVE', or 'RESTRICT'")
    notes: Optional[str] = Field(None, max_length=500)
    restrict_duration_minutes: Optional[int] = Field(15, ge=1, le=1440)


class RestrictionCreateRequest(BaseModel):
    user_id: int = Field(..., description="User ID to restrict")
    room_id: Optional[int] = Field(None, description="Room ID (None for global)")
    restriction_type: RestrictionType = Field(default=RestrictionType.READ_ONLY)
    reason: Optional[str] = Field("Violating discussion guidelines", max_length=500)
    duration_minutes: int = Field(default=15, ge=1, le=1440)

    @field_validator("reason", mode="before")
    @classmethod
    def clean_reason(cls, v: Optional[str]) -> str:
        if isinstance(v, str) and v.strip():
            return v.strip()
        return "Violating discussion guidelines"


class RestrictionResponse(BaseModel):
    id: int
    user_id: int
    username: Optional[str] = None
    room_id: Optional[int] = None
    restriction_type: str
    reason: str
    unique_reporter_count: int
    coordination_score: float
    is_active: bool
    starts_at: datetime
    expires_at: datetime
    appeal_status: str
    appeal_reason: Optional[str] = None
    appealed_at: Optional[datetime] = None


class RestrictionLiftRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=500)


class AppealCreateRequest(BaseModel):
    reason: str = Field(..., min_length=5, max_length=1000)

    @field_validator("reason")
    @classmethod
    def validate_appeal_reason(cls, v: str) -> str:
        stripped = v.strip()
        if len(stripped) < 5:
            raise ValueError("Appeal explanation must be at least 5 characters.")
        return stripped


class AppealReviewRequest(BaseModel):
    approve: bool = Field(..., description="True to approve appeal and lift restriction, False to reject")
    review_notes: Optional[str] = Field(None, max_length=500)


class BlockCreateRequest(BaseModel):
    blocked_id: int = Field(..., description="User ID to block")
    room_id: Optional[int] = Field(None, description="Optional room ID for room-scoped block")


class BlockResponse(BaseModel):
    id: int
    blocker_id: int
    blocked_id: int
    blocked_username: Optional[str] = None
    room_id: Optional[int] = None
    created_at: datetime
