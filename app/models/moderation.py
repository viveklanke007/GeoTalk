import enum
from sqlalchemy import (
    Column, Integer, String, Text, Boolean, DateTime, ForeignKey,
    Float, Enum, UniqueConstraint, Index
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class ReportReason(str, enum.Enum):
    ABUSIVE_LANGUAGE = "ABUSIVE_LANGUAGE"
    HARASSMENT = "HARASSMENT"
    THREATS = "THREATS"
    SPAM = "SPAM"
    DISRUPTIVE_BEHAVIOR = "DISRUPTIVE_BEHAVIOR"
    COMMUNITY_VIOLATION = "COMMUNITY_VIOLATION"


class ReportStatus(str, enum.Enum):
    PENDING = "PENDING"
    AUTO_RESTRICTED = "AUTO_RESTRICTED"
    RESOLVED = "RESOLVED"
    DISMISSED = "DISMISSED"
    UNDER_APPEAL = "UNDER_APPEAL"


class RestrictionType(str, enum.Enum):
    READ_ONLY = "READ_ONLY"
    ROOM_MUTE = "ROOM_MUTE"
    ACCOUNT_SUSPENSION = "ACCOUNT_SUSPENSION"


class AppealStatus(str, enum.Enum):
    NONE = "NONE"
    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class Report(Base):
    __tablename__ = "reports"

    id = Column(Integer, primary_key=True, autoincrement=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, index=True)
    reporter_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    reported_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    message_id = Column(Integer, ForeignKey("messages.id", ondelete="SET NULL"), nullable=True, index=True)
    reason_category = Column(Enum(ReportReason), nullable=False)
    explanation = Column(Text, nullable=True)
    status = Column(Enum(ReportStatus), default=ReportStatus.PENDING, nullable=False, index=True)
    evidence_context = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)

    # Relationships
    room = relationship("Room", back_populates="reports")
    reporter = relationship("User", foreign_keys=[reporter_id], back_populates="reports_filed")
    reported_user = relationship("User", foreign_keys=[reported_user_id], back_populates="reports_received")
    message = relationship("Message", back_populates="reports")

    __table_args__ = (
        UniqueConstraint("room_id", "reporter_id", "reported_user_id", "message_id", name="uq_report_duplicate_prevention"),
        Index("ix_reports_target_room_status", "reported_user_id", "room_id", "status"),
    )


class Restriction(Base):
    __tablename__ = "restrictions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=True, index=True)
    restriction_type = Column(Enum(RestrictionType), default=RestrictionType.READ_ONLY, nullable=False)
    reason = Column(Text, nullable=False)
    unique_reporter_count = Column(Integer, default=0, nullable=False)
    coordination_score = Column(Float, default=0.0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False, index=True)
    starts_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False, index=True)
    appeal_status = Column(Enum(AppealStatus), default=AppealStatus.NONE, nullable=False, index=True)
    appeal_reason = Column(Text, nullable=True)
    appealed_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    review_notes = Column(Text, nullable=True)

    # Relationships
    user = relationship("User", foreign_keys=[user_id], back_populates="restrictions")
    room = relationship("Room", back_populates="restrictions")
    reviewer = relationship("User", foreign_keys=[reviewed_by_id])

    __table_args__ = (
        Index("ix_restrictions_active_lookup", "user_id", "room_id", "is_active", "expires_at"),
    )


class Block(Base):
    __tablename__ = "blocks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    blocker_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    blocked_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    blocker = relationship("User", foreign_keys=[blocker_id], back_populates="blocks_initiated")
    blocked = relationship("User", foreign_keys=[blocked_id], back_populates="blocks_received")
    room = relationship("Room")

    __table_args__ = (
        UniqueConstraint("blocker_id", "blocked_id", "room_id", name="uq_user_block"),
    )


class ModerationAction(Base):
    __tablename__ = "moderation_actions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    action_type = Column(String(64), nullable=False, index=True)
    target_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="SET NULL"), nullable=True, index=True)
    moderator_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    restriction_id = Column(Integer, ForeignKey("restrictions.id", ondelete="SET NULL"), nullable=True)
    report_id = Column(Integer, ForeignKey("reports.id", ondelete="SET NULL"), nullable=True)
    reason = Column(Text, nullable=False)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)

    # Relationships
    target_user = relationship("User", foreign_keys=[target_user_id])
    room = relationship("Room")
    moderator = relationship("User", foreign_keys=[moderator_id])
    restriction = relationship("Restriction")
    report = relationship("Report")
