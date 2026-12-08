from datetime import datetime, timezone
from typing import List, Optional
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.models.message import Message, MessageAttachment
from app.models.room import Room, RoomMember, RoomStatus
from app.models.user import User
from app.models.moderation import Restriction, RestrictionType


def format_attachment_dict(att: MessageAttachment) -> dict:
    return {
        "id": att.id,
        "media_type": att.media_type,
        "content_type": att.content_type,
        "original_filename": att.original_filename,
        "file_size": att.file_size,
        "width": att.width,
        "height": att.height,
        "duration_seconds": att.duration_seconds,
        "url": f"/api/attachments/{att.id}",
        "download_url": f"/api/attachments/{att.id}/download",
        "thumbnail_url": f"/api/attachments/{att.id}/thumbnail" if att.thumbnail_filename else None
    }


def format_reactions_summary(msg: Message, current_user_id: Optional[int] = None) -> List[dict]:
    """
    Summarizes message reactions into grouped counts:
    [
      {"emoji": "👍", "count": 2, "user_reacted": True, "user_ids": [1, 2]},
      {"emoji": "❤️", "count": 1, "user_reacted": False, "user_ids": [3]}
    ]
    """
    if not hasattr(msg, "reactions") or not msg.reactions:
        return []

    counts: dict = {}
    user_emojis = set()
    emoji_users: dict = {}
    for r in msg.reactions:
        counts[r.emoji] = counts.get(r.emoji, 0) + 1
        if r.emoji not in emoji_users:
            emoji_users[r.emoji] = []
        emoji_users[r.emoji].append(r.user_id)
        if current_user_id and r.user_id == current_user_id:
            user_emojis.add(r.emoji)

    return [
        {
            "emoji": emoji,
            "count": count,
            "user_reacted": emoji in user_emojis,
            "user_ids": emoji_users.get(emoji, [])
        }
        for emoji, count in counts.items()
    ]


def toggle_message_reaction(
    db: Session,
    message_id: int,
    user_id: int,
    emoji: str
) -> List[dict]:
    """
    Toggles a reaction for a user on a message.
    1 reaction per user per message.
    If same emoji: removed.
    If different emoji: updated.
    If none: created.
    """
    from app.models.message import MessageReaction

    rx = db.query(MessageReaction).filter_by(message_id=message_id, user_id=user_id).first()
    if rx:
        if rx.emoji == emoji:
            db.delete(rx)
            db.commit()
        else:
            rx.emoji = emoji
            rx.created_at = datetime.now(timezone.utc)
            db.commit()
    else:
        new_rx = MessageReaction(
            message_id=message_id,
            user_id=user_id,
            emoji=emoji
        )
        db.add(new_rx)
        db.commit()

    msg = db.query(Message).filter_by(id=message_id).first()
    return format_reactions_summary(msg, current_user_id=user_id)


def get_room_messages(
    db: Session,
    room_id: int,
    limit: int = 50,
    blocker_id: Optional[int] = None,
    before_id: Optional[int] = None
) -> List[dict]:
    """
    Retrieves bounded, chronologically sorted recent messages for a room.
    Excludes soft-deleted messages and messages from blocked users.
    Supports backward pagination with before_id.
    """
    query = db.query(Message).filter(
        Message.room_id == room_id,
        Message.is_deleted == False
    )

    if before_id is not None:
        query = query.filter(Message.id < before_id)

    if blocker_id:
        from app.models.moderation import Block
        blocked_rows = db.query(Block.blocked_id).filter(
            Block.blocker_id == blocker_id,
            or_(Block.room_id == room_id, Block.room_id.is_(None))
        ).all()
        blocked_ids = [r[0] for r in blocked_rows]
        if blocked_ids:
            query = query.filter(~Message.user_id.in_(blocked_ids))

    if before_id is not None:
        messages = query.order_by(Message.id.desc()).limit(limit).all()
        messages = sorted(messages, key=lambda m: m.id)
    else:
        messages = query.order_by(Message.created_at.asc()).limit(limit).all()

    result = []
    for msg in messages:
        sender_username = "Unknown"
        sender_avatar = "preset_1.png"
        if msg.user and msg.user.profile:
            sender_username = msg.user.profile.username
            sender_avatar = msg.user.profile.avatar

        attachments_list = []
        if hasattr(msg, "attachments") and msg.attachments:
            for att in msg.attachments:
                if not att.is_deleted:
                    attachments_list.append(format_attachment_dict(att))

        result.append({
            "id": msg.id,
            "room_id": msg.room_id,
            "user_id": msg.user_id,
            "username": sender_username,
            "avatar": sender_avatar,
            "content": msg.content or "",
            "attachments": attachments_list,
            "reactions": format_reactions_summary(msg, current_user_id=blocker_id),
            "created_at": msg.created_at
        })
    return result


def is_user_subject_to_read_only(db: Session, user_id: int, room_id: int) -> bool:
    """
    Checks if user is currently subject to an active read-only moderation restriction.
    Applies if restriction is active, unexpired, and targets this room or applies globally.
    """
    now = datetime.now(timezone.utc)
    active_restriction = db.query(Restriction).filter(
        Restriction.user_id == user_id,
        Restriction.restriction_type == RestrictionType.READ_ONLY,
        Restriction.is_active == True,
        Restriction.expires_at > now,
        or_(
            Restriction.room_id == room_id,
            Restriction.room_id.is_(None)
        )
    ).first()
    return active_restriction is not None


def persist_message(
    db: Session,
    room_id: int,
    user_id: int,
    content: str = "",
    attachment_ids: Optional[List[int]] = None
) -> Message:
    """
    Persists a new valid message in MongoDB and associates verified uploaded attachments.
    """
    msg = Message(
        room_id=room_id,
        user_id=user_id,
        content=(content or "").strip(),
        is_deleted=False,
        created_at=datetime.now(timezone.utc)
    )
    db.add(msg)
    db.flush()

    if attachment_ids:
        # Link unattached attachments belonging to this user and room
        attachments = db.query(MessageAttachment).filter(
            MessageAttachment.id.in_(attachment_ids),
            MessageAttachment.room_id == room_id,
            MessageAttachment.uploader_id == user_id,
            MessageAttachment.message_id.is_(None),
            MessageAttachment.is_deleted == False
        ).all()
        for att in attachments:
            att.message_id = msg.id

    db.commit()
    db.refresh(msg)
    return msg
