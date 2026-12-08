from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, List
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from app.config import get_settings

settings = get_settings()


class RoomCreateRequest(BaseModel):
    name: str = Field(..., min_length=3, max_length=120)
    description: Optional[str] = Field(None, max_length=1000)
    category: Optional[str] = Field("general", max_length=50)
    center_latitude: Optional[float] = Field(None, ge=-90.0, le=90.0)
    center_longitude: Optional[float] = Field(None, ge=-180.0, le=180.0)
    latitude: Optional[float] = Field(None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(None, ge=-180.0, le=180.0)
    radius_meters: Optional[int] = Field(settings.ROOM_DEFAULT_RADIUS_METERS)
    duration_hours: Optional[int] = Field(settings.ROOM_DEFAULT_DURATION_HOURS)

    @model_validator(mode="before")
    @classmethod
    def resolve_coordinates(cls, data):
        if isinstance(data, dict):
            if data.get("center_latitude") is None and data.get("latitude") is not None:
                data["center_latitude"] = data["latitude"]
            if data.get("center_longitude") is None and data.get("longitude") is not None:
                data["center_longitude"] = data["longitude"]
            if data.get("center_latitude") is None or data.get("center_longitude") is None:
                raise ValueError("Both center_latitude and center_longitude (or latitude and longitude) are required.")
        return data

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("Room name must be at least 3 characters.")
        return v

    @field_validator("radius_meters")
    @classmethod
    def validate_radius(cls, v: int) -> int:
        if v not in settings.allowed_radii:
            raise ValueError(f"Radius {v}m not allowed. Choose from: {settings.allowed_radii}")
        return v

    @field_validator("duration_hours")
    @classmethod
    def validate_duration(cls, v: int) -> int:
        if v not in settings.allowed_durations:
            raise ValueError(f"Duration {v}h not allowed. Choose from: {settings.allowed_durations}")
        return v


class LocationVerifyRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    accuracy: Optional[float] = Field(None, ge=0.0)


class LocationVerifyResponse(BaseModel):
    valid: bool
    latitude: float
    longitude: float
    accuracy: Optional[float] = None
    is_accuracy_reliable: bool
    message: str


class RoomResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_code: str
    name: str
    description: Optional[str] = None
    category: str
    center_latitude: float
    center_longitude: float
    radius_meters: int
    duration_hours: int
    status: str
    expires_at: datetime
    created_at: datetime
    creator_id: Optional[int] = None
    creator_username: str
    creator_avatar: str
    member_count: int = 0
    distance_meters: Optional[float] = None
    is_in_zone: Optional[bool] = None
    remaining_seconds: int = 0
    is_creator: Optional[bool] = False
    is_member: Optional[bool] = False


class RoomJoinRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    accuracy: Optional[float] = Field(None, ge=0.0)


class RoomJoinResponse(BaseModel):
    success: bool
    room_id: int
    room_name: str
    distance_meters: float
    radius_meters: int
    is_in_zone: bool
    message: str


class RoomRecheckRequest(BaseModel):
    latitude: float = Field(..., ge=-90.0, le=90.0)
    longitude: float = Field(..., ge=-180.0, le=180.0)
    accuracy: Optional[float] = Field(None, ge=0.0)


class RoomRecheckResponse(BaseModel):
    status: str  # in_zone, warning_grace_period, grace_period_expired, inaccurate_reading
    distance_meters: float
    radius_meters: int
    is_in_zone: bool
    outside_seconds: Optional[float] = None
    remaining_grace_seconds: Optional[float] = None
    message: str
