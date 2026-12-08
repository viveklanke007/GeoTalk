from datetime import datetime, timezone
from typing import List
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models.user import User
from app.models.room import Room, RoomMember
from app.models.poll import Poll
from app.schemas.polls import PollCreateRequest, PollVoteRequest, PollResponse
from app.services.poll_service import (
    create_poll,
    get_room_polls,
    get_poll_by_id,
    vote_poll,
    close_poll
)
from app.websocket.chat import manager

router = APIRouter(tags=["Polls"])


@router.post(
    "/api/rooms/{room_id}/polls",
    response_model=PollResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new poll in a room"
)
async def create_room_poll(
    room_id: int,
    request: PollCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Creates a poll in the specified room."""
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")

    # Verify room membership
    member = db.query(RoomMember).filter_by(room_id=room_id, user_id=current_user.id, is_active=True).first()
    if not member and (room.creator_id == current_user.id or current_user.is_admin):
        # Auto-ensure creator is active member
        member = db.query(RoomMember).filter_by(room_id=room_id, user_id=current_user.id).first()
        now = datetime.now(timezone.utc)
        if member:
            member.is_active = True
            member.is_in_zone = True
            member.last_seen_at = now
        else:
            member = RoomMember(
                room_id=room.id,
                user_id=current_user.id,
                joined_at=now,
                last_seen_at=now,
                last_latitude=room.center_latitude,
                last_longitude=room.center_longitude,
                distance_meters=0.0,
                is_in_zone=True,
                is_active=True
            )
            db.add(member)
        db.commit()

    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You must be an active member of this room to create a poll."
        )

    poll_dict = create_poll(
        db=db,
        room_id=room_id,
        creator=current_user,
        question=request.question,
        options=request.options
    )

    # Broadcast poll_created over WebSocket
    try:
        broadcast_payload = dict(poll_dict)
        # Avoid leaking private caller vote in public room broadcast
        broadcast_payload["user_voted_option_id"] = None
        if broadcast_payload.get("created_at"):
            broadcast_payload["created_at"] = broadcast_payload["created_at"].isoformat()
        if broadcast_payload.get("closed_at"):
            broadcast_payload["closed_at"] = broadcast_payload["closed_at"].isoformat()

        await manager.broadcast_to_room(room_id, {
            "type": "poll_created",
            "poll": broadcast_payload
        })
    except Exception:
        pass

    return poll_dict


@router.get(
    "/api/rooms/{room_id}/polls",
    response_model=List[PollResponse],
    summary="List all polls in a room"
)
def list_room_polls(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieves all polls for the room, including vote counts and caller's vote status."""
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")

    member = db.query(RoomMember).filter_by(room_id=room_id, user_id=current_user.id).first()
    if not member and (room.creator_id == current_user.id or current_user.is_admin):
        member = RoomMember(
            room_id=room.id,
            user_id=current_user.id,
            joined_at=datetime.now(timezone.utc),
            last_seen_at=datetime.now(timezone.utc),
            last_latitude=room.center_latitude,
            last_longitude=room.center_longitude,
            distance_meters=0.0,
            is_in_zone=True,
            is_active=True
        )
        db.add(member)
        db.commit()

    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You must be a member of this room to view polls."
        )

    return get_room_polls(db, room_id, current_user.id)


@router.post(
    "/api/polls/{poll_id}/vote",
    response_model=PollResponse,
    summary="Vote on a poll option"
)
async def cast_poll_vote(
    poll_id: int,
    request: PollVoteRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Casts a vote on a poll option. Caller can only vote once."""
    poll = db.query(Poll).filter(Poll.id == poll_id).first()
    if not poll:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poll not found.")

    member = db.query(RoomMember).filter_by(room_id=poll.room_id, user_id=current_user.id, is_active=True).first()
    if not member and (poll.room.creator_id == current_user.id or current_user.is_admin):
        member = db.query(RoomMember).filter_by(room_id=poll.room_id, user_id=current_user.id).first()
        now = datetime.now(timezone.utc)
        if member:
            member.is_active = True
            member.is_in_zone = True
            member.last_seen_at = now
        else:
            member = RoomMember(
                room_id=poll.room.id,
                user_id=current_user.id,
                joined_at=now,
                last_seen_at=now,
                last_latitude=poll.room.center_latitude,
                last_longitude=poll.room.center_longitude,
                distance_meters=0.0,
                is_in_zone=True,
                is_active=True
            )
            db.add(member)
        db.commit()

    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You must be an active member of this room to vote."
        )

    updated_poll = vote_poll(db, poll_id, current_user, request.option_id)

    # Broadcast updated vote count to room participants
    try:
        await manager.broadcast_to_room(poll.room_id, {
            "type": "poll_voted",
            "poll_id": poll_id,
            "total_votes": updated_poll["total_votes"],
            "options": updated_poll["options"]
        })
    except Exception:
        pass

    return updated_poll


@router.post(
    "/api/polls/{poll_id}/close",
    response_model=PollResponse,
    summary="Close an active poll"
)
async def close_room_poll(
    poll_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Closes an active poll. Only creator, room creator, or admin may close."""
    closed_poll = close_poll(db, poll_id, current_user)

    try:
        await manager.broadcast_to_room(closed_poll["room_id"], {
            "type": "poll_closed",
            "poll_id": poll_id,
            "closed_at": closed_poll["closed_at"].isoformat() if closed_poll["closed_at"] else None
        })
    except Exception:
        pass

    return closed_poll
