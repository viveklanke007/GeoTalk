import re
from datetime import datetime
from typing import Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator


class UserPublicProfile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    username: str
    avatar: str
    bio: Optional[str] = None
    created_at: datetime


class UserPrivateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    is_admin: bool
    is_suspended: bool
    profile: Optional[UserPublicProfile] = None
    created_at: datetime


class RegisterRequest(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., min_length=8, max_length=128)
    username: str = Field(..., min_length=3, max_length=30)
    bio: Optional[str] = Field(None, max_length=500)
    avatar: Optional[str] = Field("preset_1.png", max_length=255)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        v = v.strip().lower()
        pattern = r"^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$"
        if not re.match(pattern, v):
            raise ValueError("Invalid email format")
        return v

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r"^[a-zA-Z0-9_]{3,30}$", v):
            raise ValueError("Username must be between 3 and 30 characters and contain only letters, numbers, and underscores")
        return v

    @field_validator("bio")
    @classmethod
    def clean_bio(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v = v.strip()
            return v if v else None
        return None


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=255)
    password: str = Field(..., max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower()


class ProfileUpdateRequest(BaseModel):
    username: Optional[str] = Field(None, min_length=3, max_length=30)
    avatar: Optional[str] = Field(None, max_length=255)
    bio: Optional[str] = Field(None, max_length=500)

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v = v.strip()
            if not re.match(r"^[a-zA-Z0-9_]{3,30}$", v):
                raise ValueError("Username must be between 3 and 30 characters and contain only letters, numbers, and underscores")
            return v
        return None

    @field_validator("bio")
    @classmethod
    def clean_bio(cls, v: Optional[str]) -> Optional[str]:
        if v is not None:
            v = v.strip()
            return v
        return None


class MessageResponse(BaseModel):
    success: bool
    message: str
