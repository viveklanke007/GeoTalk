import enum
from sqlalchemy import (
    Column, Integer, String, Text, Boolean, DateTime, ForeignKey,
    DECIMAL, Float, Enum, UniqueConstraint, Index
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class RoomStatus(str, enum.Enum):
    ACTIVE = "ACTIVE"
    EXPIRED = "EXPIRED"
    CLOSED = "CLOSED"


class Room(Base):
    __tablename__ = "rooms"

    id = Column(Integer, primary_key=True, autoincrement=True)
    room_code = Column(String(32), unique=True, nullable=False, index=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    category = Column(String(50), nullable=False, default="general", index=True)
    center_latitude = Column(DECIMAL(10, 7), nullable=False)
    center_longitude = Column(DECIMAL(10, 7), nullable=False)
    radius_meters = Column(Integer, nullable=False, default=600)
    duration_hours = Column(Integer, nullable=False, default=6)
    status = Column(Enum(RoomStatus), default=RoomStatus.ACTIVE, nullable=False, index=True)
    creator_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    closed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    creator = relationship("User", back_populates="created_rooms", foreign_keys=[creator_id])
    members = relationship("RoomMember", back_populates="room", cascade="all, delete-orphan")
    messages = relationship("Message", back_populates="room", cascade="all, delete-orphan")
    polls = relationship("Poll", back_populates="room", cascade="all, delete-orphan")
    reports = relationship("Report", back_populates="room", cascade="all, delete-orphan")
    restrictions = relationship("Restriction", back_populates="room", cascade="all, delete-orphan")
    attachments = relationship("MessageAttachment", back_populates="room", cascade="all, delete-orphan")


class RoomMember(Base):
    __tablename__ = "room_members"

    id = Column(Integer, primary_key=True, autoincrement=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    joined_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_seen_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
    last_latitude = Column(DECIMAL(10, 7), nullable=True)
    last_longitude = Column(DECIMAL(10, 7), nullable=True)
    distance_meters = Column(Float, nullable=True)
    is_in_zone = Column(Boolean, default=True, nullable=False)
    outside_since = Column(DateTime(timezone=True), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False, index=True)
    left_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    room = relationship("Room", back_populates="members")
    user = relationship("User", back_populates="room_memberships")

    __table_args__ = (
        UniqueConstraint("room_id", "user_id", name="uq_room_user_membership"),
        Index("ix_room_member_active_status", "room_id", "is_active"),
    )
