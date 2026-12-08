from sqlalchemy import (
    Column, Integer, String, Text, Boolean, DateTime, ForeignKey, Index, Float, UniqueConstraint
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.database import Base


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    content = Column(Text, nullable=False, default="")
    is_deleted = Column(Boolean, default=False, nullable=False)
    deleted_by_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    deleted_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)

    # Relationships
    room = relationship("Room", back_populates="messages")
    user = relationship("User", back_populates="messages", foreign_keys=[user_id])
    deleted_by = relationship("User", foreign_keys=[deleted_by_id])
    reports = relationship("Report", back_populates="message")
    attachments = relationship("MessageAttachment", back_populates="message", cascade="all, delete-orphan", order_by="MessageAttachment.id")
    reactions = relationship("MessageReaction", back_populates="message", cascade="all, delete-orphan", order_by="MessageReaction.id")

    __table_args__ = (
        Index("ix_messages_room_created", "room_id", "created_at"),
    )


class MessageReaction(Base):
    __tablename__ = "message_reactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    message_id = Column(Integer, ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    emoji = Column(String(32), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    message = relationship("Message", back_populates="reactions")
    user = relationship("User")

    __table_args__ = (
        UniqueConstraint("message_id", "user_id", name="uq_message_user_reaction"),
        Index("ix_reactions_message_user", "message_id", "user_id"),
    )


class MessageAttachment(Base):
    __tablename__ = "message_attachments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    message_id = Column(Integer, ForeignKey("messages.id", ondelete="CASCADE"), nullable=True, index=True)
    room_id = Column(Integer, ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, index=True)
    uploader_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    media_type = Column(String(32), nullable=False, index=True)  # IMAGE, VIDEO, AUDIO, VOICE, DOCUMENT, STICKER
    content_type = Column(String(100), nullable=False)
    original_filename = Column(String(255), nullable=False)
    storage_filename = Column(String(255), unique=True, nullable=False, index=True)
    file_path = Column(String(500), nullable=False)
    thumbnail_filename = Column(String(255), nullable=True)
    file_size = Column(Integer, nullable=False)
    width = Column(Integer, nullable=True)
    height = Column(Integer, nullable=True)
    duration_seconds = Column(Float, nullable=True)
    is_deleted = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)

    # Relationships
    message = relationship("Message", back_populates="attachments")
    room = relationship("Room")
    uploader = relationship("User", foreign_keys=[uploader_id])

    __table_args__ = (
        Index("ix_attachments_room_created", "room_id", "created_at"),
        Index("ix_attachments_uploader", "uploader_id"),
    )
