from app.database import Base
from app.models.user import User, Profile, SessionModel
from app.models.room import Room, RoomMember, RoomStatus
from app.models.message import Message, MessageAttachment, MessageReaction
from app.models.poll import Poll, PollOption, PollVote
from app.models.moderation import (
    Report, Restriction, Block, ModerationAction,
    ReportReason, ReportStatus, RestrictionType, AppealStatus
)
from app.mongo_engine import init_mongo_relationships

# Wire MongoDB-aware relationships across all model classes
init_mongo_relationships(Base)

__all__ = [
    "Base",
    "User",
    "Profile",
    "SessionModel",
    "Room",
    "RoomMember",
    "RoomStatus",
    "Message",
    "MessageAttachment",
    "MessageReaction",
    "Poll",
    "PollOption",
    "PollVote",
    "Report",
    "Restriction",
    "Block",
    "ModerationAction",
    "ReportReason",
    "ReportStatus",
    "RestrictionType",
    "AppealStatus",
]
