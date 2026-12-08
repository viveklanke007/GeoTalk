import logging
from datetime import datetime, timezone
from typing import Optional, List
from sqlalchemy.orm import Session

from app.models.room import Room, RoomMember, RoomStatus
from app.models.message import Message, MessageAttachment
from app.models.poll import Poll

logger = logging.getLogger("zonetalk.expiry_service")


def get_current_utc_time() -> datetime:
    """Returns current datetime in UTC."""
    return datetime.now(timezone.utc)


def is_room_expired(room: Room) -> bool:
    """Checks if room expiration timestamp has elapsed."""
    if not room or not room.expires_at:
        return True

    expires_at = room.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    return expires_at <= get_current_utc_time()


def expire_and_cleanup_room(
    db: Session,
    room: Room,
    target_status: RoomStatus = RoomStatus.EXPIRED,
    closed_at: Optional[datetime] = None,
    purge_membership_records: bool = False
) -> bool:
    """
    Authoritative, idempotent lifecycle transition and temporary data cleanup for rooms.
    
    Actions performed atomically:
    1. Idempotence verification: avoids repeating work if room already reached target status or was manually closed.
    2. Status transition: updates room.status to target_status (EXPIRED or CLOSED) and records closed_at.
    3. Deactivates all active room memberships and scrubs sensitive real-time location telemetry (coordinates, distance).
    4. Cleans up physical media files and purges temporary room attachments.
    5. Purges temporary room messages from MongoDB (while preserving audit/moderation Report records with message_id set to NULL).
    6. Purges temporary room polls (cascading to options and votes).
    7. Optionally purges membership records if full retention purge is requested.
    8. Preserves permanent User accounts, Profiles, custom avatars, and Moderation/Security audit logs.

    Returns True if newly transitioned and cleaned up, False if already processed.
    """
    if room.status == target_status:
        return False
    if target_status == RoomStatus.EXPIRED and room.status == RoomStatus.CLOSED:
        return False

    now = closed_at or get_current_utc_time()
    room.status = target_status
    if not room.closed_at:
        room.closed_at = now

    # 1. Deactivate active memberships and scrub sensitive location telemetry
    db.query(RoomMember).filter(
        RoomMember.room_id == room.id,
        RoomMember.is_active == True
    ).update({
        "is_active": False,
        "is_in_zone": False,
        "left_at": now,
        "last_latitude": None,
        "last_longitude": None,
        "distance_meters": None,
        "outside_since": None
    }, synchronize_session="fetch")

    # 2. Clean up physical media files and purge temporary room attachments safely
    from app.services.media_service import delete_attachment_files
    room_attachments = db.query(MessageAttachment).filter(MessageAttachment.room_id == room.id).all()
    for att in room_attachments:
        try:
            delete_attachment_files(att)
        except Exception as e:
            logger.warning(f"Failed deleting physical file for attachment {att.id}: {e}")
    db.query(MessageAttachment).filter(MessageAttachment.room_id == room.id).delete(synchronize_session="fetch")

    # 3. Purge temporary chat messages belonging to the room
    # Foreign key on reports.message_id is SET NULL, so reports remain intact for audit
    from app.models.moderation import Report
    db.query(Report).filter(Report.room_id == room.id).update({"message_id": None})

    room_msgs = db.query(Message).filter(Message.room_id == room.id).all()
    msg_ids = [m.id for m in room_msgs]
    if msg_ids:
        from app.models.message import MessageReaction
        db.query(MessageReaction).filter(MessageReaction.message_id.in_(msg_ids)).delete(synchronize_session="fetch")
    db.query(Message).filter(Message.room_id == room.id).delete(synchronize_session="fetch")

    # 4. Purge temporary polls belonging to the room (cascades to options and votes)
    room_polls = db.query(Poll).filter(Poll.room_id == room.id).all()
    poll_ids = [p.id for p in room_polls]
    if poll_ids:
        from app.models.poll import PollOption, PollVote
        db.query(PollVote).filter(PollVote.poll_id.in_(poll_ids)).delete(synchronize_session="fetch")
        db.query(PollOption).filter(PollOption.poll_id.in_(poll_ids)).delete(synchronize_session="fetch")
    db.query(Poll).filter(Poll.room_id == room.id).delete(synchronize_session="fetch")

    # 5. Optionally purge membership records if complete deletion is requested
    if purge_membership_records:
        db.query(RoomMember).filter(RoomMember.room_id == room.id).delete(synchronize_session="fetch")

    db.commit()
    logger.info(f"Room {room.id} ({room.room_code}) transitioned to {target_status.value} and cleaned up.")
    return True


def check_and_update_room_expiry(room: Room, db: Session) -> bool:
    """
    Checks room expiry and atomically cleans up and marks EXPIRED if overdue.
    Returns True if room is expired.
    """
    if room.status == RoomStatus.EXPIRED:
        return True
    if room.status == RoomStatus.CLOSED:
        return False

    if is_room_expired(room):
        expire_and_cleanup_room(db, room, target_status=RoomStatus.EXPIRED)
        return True

    return False


def expire_overdue_rooms(db: Session, batch_size: int = 50) -> List[int]:
    """
    Identifies and cleans up active rooms past their expiration timestamp in a bounded batch.
    Uses row locking with 'SKIP LOCKED' to prevent duplicate concurrent processing.
    Returns list of newly expired room IDs.
    """
    now = get_current_utc_time()
    from app.mongo_engine import get_mongo_db
    mongo_db = get_mongo_db()
    claimed_rooms = []
    for _ in range(batch_size):
        claimed = mongo_db["rooms"].find_one_and_update(
            {"status": RoomStatus.ACTIVE.value, "expires_at": {"$lte": now}},
            {"$set": {"status": "EXPIRING"}},
            sort=[("expires_at", 1)]
        )
        if not claimed:
            break
        r = db.query(Room).filter(Room.id == claimed["_id"]).first()
        if r:
            r.status = RoomStatus.ACTIVE
            claimed_rooms.append(r)
        else:
            mongo_db["rooms"].update_one(
                {"_id": claimed["_id"]},
                {"$set": {"status": RoomStatus.EXPIRED.value}}
            )

    expired_ids = []
    for room in claimed_rooms:
        if expire_and_cleanup_room(db, room, target_status=RoomStatus.EXPIRED):
            expired_ids.append(room.id)

    return expired_ids
