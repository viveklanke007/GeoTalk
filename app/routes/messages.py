from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models.user import User
from app.models.room import Room, RoomMember
from app.models.message import Message
from app.models.room import RoomStatus
from app.schemas.chat import (
    MessageHistoryResponse, ChatMessageItem,
    MessageReactionRequest, MessageReactionResponse
)
from app.services.chat_service import (
    get_room_messages,
    toggle_message_reaction,
    is_user_subject_to_read_only
)
from app.services.expiry_service import check_and_update_room_expiry

router = APIRouter(prefix="/api/rooms", tags=["Messages & History"])
messages_router = APIRouter(prefix="/api/messages", tags=["Messages & Reactions"])


@router.get(
    "/{room_id}/messages",
    response_model=MessageHistoryResponse,
    summary="Get recent message history for a room"
)
def get_messages(
    room_id: int,
    limit: int = Query(50, ge=1, le=100, description="Max messages to fetch"),
    before_id: Optional[int] = Query(None, description="Fetch messages prior to this message ID"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Returns bounded recent discussion history for active room members.
    Excludes soft-deleted messages.
    """
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Room not found."
        )

    # Check room membership: user must be or have been a member
    member = db.query(RoomMember).filter_by(room_id=room_id, user_id=current_user.id).first()
    if not member:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You must be a member of this room to access message history."
        )

    # Check room expiry
    check_and_update_room_expiry(room, db)

    messages = get_room_messages(db, room_id, limit=limit, blocker_id=current_user.id, before_id=before_id)
    return {
        "room_id": room_id,
        "count": len(messages),
        "messages": messages
    }


@messages_router.post(
    "/{message_id}/reactions",
    response_model=MessageReactionResponse,
    summary="Toggle a reaction on a message"
)
async def react_to_message(
    message_id: int,
    payload: MessageReactionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Toggles reaction for current user on the message (1 active reaction per user).
    Broadcasts message_reaction over WebSocket.
    """
    msg = db.query(Message).filter(Message.id == message_id, Message.is_deleted == False).first()
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")

    room = db.query(Room).filter(Room.id == msg.room_id).first()
    if not room or room.status != RoomStatus.ACTIVE or check_and_update_room_expiry(room, db):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is closed or expired.")

    # Check active membership
    member = db.query(RoomMember).filter_by(room_id=msg.room_id, user_id=current_user.id, is_active=True).first()
    if not member:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Must be an active room member to react.")

    # Check read-only
    if is_user_subject_to_read_only(db, current_user.id, msg.room_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are currently in read-only mode and cannot react.")

    reactions = toggle_message_reaction(db, message_id, current_user.id, payload.emoji)

    # Broadcast reaction to room over WebSocket
    try:
        from app.websocket.chat import manager
        await manager.broadcast_to_room(msg.room_id, {
            "type": "message_reaction",
            "message_id": message_id,
            "reactions": reactions
        })
    except Exception as e:
        print(f"[GeoTalk WARNING] WebSocket reaction broadcast error: {e}")

    return {
        "message_id": message_id,
        "reactions": reactions
    }


@router.post(
    "/{room_id}/messages/{message_id}/reactions",
    response_model=MessageReactionResponse,
    summary="Toggle a reaction on a message inside a room"
)
async def react_to_message_in_room(
    room_id: int,
    message_id: int,
    payload: MessageReactionRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    return await react_to_message(message_id, payload, current_user, db)


@messages_router.delete(
    "/{message_id}",
    summary="Delete a message (Author, room creator, or admin)"
)
async def delete_message_endpoint(
    message_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    from app.services.moderation_service import soft_delete_message
    msg = soft_delete_message(db, message_id, current_user, "Deleted by user")
    try:
        from app.websocket.chat import manager
        await manager.broadcast_to_room(msg.room_id, {
            "type": "message_deleted",
            "message_id": msg.id,
            "room_id": msg.room_id
        })
    except Exception:
        pass
    return {"status": "success", "success": True, "message_id": msg.id}


