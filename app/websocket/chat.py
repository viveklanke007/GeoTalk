import time
from datetime import datetime, timezone
from typing import Dict, Set, Optional
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.config import get_settings
from app.database import SessionLocal
from app.models.room import Room, RoomMember, RoomStatus
from app.models.user import User, SessionModel
from app.models.moderation import Restriction, RestrictionType
from app.services.auth_service import get_active_session
from app.services.expiry_service import check_and_update_room_expiry
from app.services.chat_service import (
    is_user_subject_to_read_only,
    persist_message
)

settings = get_settings()
router = APIRouter(tags=["WebSocket Chat"])


class ConnectionManager:
    def __init__(self):
        # Maps room_id -> set of active WebSockets
        self.active_rooms: Dict[int, Set[WebSocket]] = {}
        # Maps WebSocket -> metadata dict
        self.socket_meta: Dict[WebSocket, dict] = {}
        # Rate-limiting: user_id -> list of float timestamps
        self.user_message_timestamps: Dict[int, list] = {}

    async def connect(
        self,
        websocket: WebSocket,
        room_id: int,
        user_id: int,
        session_id: int,
        username: str,
        avatar: str
    ):
        await websocket.accept()
        if room_id not in self.active_rooms:
            self.active_rooms[room_id] = set()
        self.active_rooms[room_id].add(websocket)
        self.socket_meta[websocket] = {
            "room_id": room_id,
            "user_id": user_id,
            "session_id": session_id,
            "username": username,
            "avatar": avatar
        }

    def disconnect(self, websocket: WebSocket) -> Optional[int]:
        meta = self.socket_meta.pop(websocket, None)
        if not meta:
            return None

        room_id = meta.get("room_id")
        if room_id and room_id in self.active_rooms:
            self.active_rooms[room_id].discard(websocket)
            if not self.active_rooms[room_id]:
                del self.active_rooms[room_id]
        return room_id

    def is_rate_limited(self, user_id: int) -> bool:
        now = time.time()
        window = float(settings.CHAT_RATE_LIMIT_WINDOW_SECONDS)
        max_msgs = settings.CHAT_RATE_LIMIT_MESSAGES

        timestamps = self.user_message_timestamps.get(user_id, [])
        # Keep only timestamps within window
        valid_timestamps = [t for t in timestamps if (now - t) <= window]
        if len(valid_timestamps) >= max_msgs:
            self.user_message_timestamps[user_id] = valid_timestamps
            return True

        valid_timestamps.append(now)
        self.user_message_timestamps[user_id] = valid_timestamps
        return False

    async def broadcast_to_room(
        self,
        room_id: int,
        message: dict,
        sender_id: Optional[int] = None,
        db: Optional[Session] = None
    ):
        if room_id not in self.active_rooms:
            return

        blocked_by_user_ids = set()
        if sender_id and db:
            from app.models.moderation import Block
            from sqlalchemy import or_
            blocked_by_rows = db.query(Block.blocker_id).filter(
                Block.blocked_id == sender_id,
                or_(Block.room_id == room_id, Block.room_id.is_(None))
            ).all()
            blocked_by_user_ids = {r[0] for r in blocked_by_rows}

        dead_sockets = []
        for socket in list(self.active_rooms[room_id]):
            meta = self.socket_meta.get(socket)
            if meta and meta.get("user_id") in blocked_by_user_ids:
                continue

            try:
                await socket.send_json(message)
            except Exception:
                dead_sockets.append(socket)

        for s in dead_sockets:
            self.disconnect(s)

    async def notify_and_close_room(self, room_id: int, reason: str = "Room has closed."):
        if room_id not in self.active_rooms:
            return

        sockets = list(self.active_rooms[room_id])
        for socket in sockets:
            try:
                await socket.send_json({
                    "type": "room_ended",
                    "reason": reason
                })
                await socket.close(code=1000)
            except Exception:
                pass
            finally:
                self.disconnect(socket)

    def get_room_online_count(self, room_id: int) -> int:
        if room_id not in self.active_rooms:
            return 0
        user_ids = {self.socket_meta[s]["user_id"] for s in self.active_rooms[room_id] if s in self.socket_meta}
        return len(user_ids)


manager = ConnectionManager()


def validate_websocket_origin(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # Native or test client

    host = websocket.headers.get("host")
    if host and (origin == f"http://{host}" or origin == f"https://{host}"):
        return True

    from app.main import allowed_origins
    return origin in allowed_origins


@router.websocket("/ws/rooms/{room_id}")
async def websocket_chat_endpoint(websocket: WebSocket, room_id: int):
    # 1. Validate Origin
    if not validate_websocket_origin(websocket):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    # 2. Extract Session Token (from cookie or header/param)
    token = (
        websocket.cookies.get(settings.SESSION_COOKIE_NAME)
        or websocket.headers.get("x-session-token")
        or websocket.query_params.get("token")
    )

    if not token:
        await websocket.close(code=4001, reason="Authentication required")
        return

    db: Session = SessionLocal()
    try:
        session_rec = get_active_session(db, token)
        if not session_rec:
            await websocket.close(code=4001, reason="Invalid or expired session")
            return

        user = session_rec.user
        if not user or not user.is_active or user.is_suspended:
            await websocket.close(code=4003, reason="Account suspended or inactive")
            return

        room = db.query(Room).filter(Room.id == room_id).first()
        if not room:
            await websocket.close(code=4004, reason="Room not found")
            return

        if check_and_update_room_expiry(room, db) or room.status != RoomStatus.ACTIVE:
            await websocket.close(code=4000, reason="Room expired or closed")
            return

        # 3. Check membership and geofence eligibility
        member = db.query(RoomMember).filter_by(
            room_id=room_id,
            user_id=user.id,
            is_active=True
        ).first()

        if not member:
            await websocket.close(code=4003, reason="Active room membership required")
            return

        if not member.is_in_zone:
            await websocket.close(code=4003, reason="User is currently outside permitted zone")
            return

        username = user.profile.username if user.profile else "Unknown"
        avatar = user.profile.avatar if user.profile else "preset_1.png"
        user_id = user.id
        session_id = session_rec.id

        # Accept connection
        await manager.connect(websocket, room_id, user_id, session_id, username, avatar)

        # Broadcast participant join / updated online count
        await manager.broadcast_to_room(room_id, {
            "type": "system",
            "message": f"{username} joined the room",
            "online_count": manager.get_room_online_count(room_id)
        })

    finally:
        db.close()

    # 4. Message Receive Loop
    try:
        while True:
            data = await websocket.receive_json()
            content = data.get("content", "").strip() if isinstance(data, dict) else str(data).strip()

            # Security check on EVERY message using fresh DB session
            db = SessionLocal()
            try:
                # Re-verify session
                s_rec = get_active_session(db, token)
                if not s_rec:
                    await websocket.send_json({"type": "error", "message": "Session expired or revoked."})
                    await websocket.close(code=4001)
                    break

                # Re-verify account suspension
                u = s_rec.user
                if not u or not u.is_active or u.is_suspended:
                    await websocket.send_json({"type": "error", "message": "Account suspended."})
                    await websocket.close(code=4003)
                    break

                # Re-verify room status and expiry
                rm = db.query(Room).filter_by(id=room_id).first()
                if not rm or check_and_update_room_expiry(rm, db) or rm.status != RoomStatus.ACTIVE:
                    await manager.notify_and_close_room(room_id, "Room has ended.")
                    break

                # Re-verify active membership & zone eligibility
                mb = db.query(RoomMember).filter_by(room_id=room_id, user_id=user_id, is_active=True).first()
                if not mb or not mb.is_in_zone:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Access denied: You are not eligible or outside the room zone."
                    })
                    continue

                # Check read-only moderation restriction
                if is_user_subject_to_read_only(db, user_id, room_id):
                    await websocket.send_json({
                        "type": "error",
                        "message": "You are currently in read-only mode and cannot send messages."
                    })
                    continue

                # Rate limiting check
                if manager.is_rate_limited(user_id):
                    await websocket.send_json({
                        "type": "error",
                        "message": "You are sending messages too quickly. Please wait a moment."
                    })
                    continue

                # Handle reaction event
                if isinstance(data, dict) and data.get("type") == "reaction":
                    if is_user_subject_to_read_only(db, user_id, room_id):
                        await websocket.send_json({
                            "type": "error",
                            "message": "You are currently in read-only mode and cannot react to messages."
                        })
                        continue

                    rx_msg_id = data.get("message_id")
                    rx_emoji = data.get("emoji")
                    if rx_msg_id and rx_emoji:
                        from app.models.message import Message as MsgModel
                        from app.services.chat_service import toggle_message_reaction
                        target_msg = db.query(MsgModel).filter_by(id=rx_msg_id, room_id=room_id, is_deleted=False).first()
                        if target_msg:
                            updated_rx = toggle_message_reaction(db, rx_msg_id, user_id, str(rx_emoji).strip()[:16])
                            await manager.broadcast_to_room(room_id, {
                                "type": "message_reaction",
                                "message_id": rx_msg_id,
                                "reactions": updated_rx
                            })
                    continue

                # Parse content and attachments
                attachment_ids = []
                if isinstance(data, dict):
                    content = str(data.get("content", "") or "").strip()
                    raw_att_ids = data.get("attachment_ids", [])
                    if isinstance(raw_att_ids, list):
                        attachment_ids = [int(i) for i in raw_att_ids if str(i).isdigit()]
                else:
                    content = str(data).strip()

                # Content length & empty check
                if not content and not attachment_ids:
                    await websocket.send_json({
                        "type": "error",
                        "message": "Message must contain either text content or an attachment (1-1000 characters)."
                    })
                    continue

                if len(content) > settings.CHAT_MESSAGE_MAX_LENGTH:
                    await websocket.send_json({
                        "type": "error",
                        "message": f"Message/caption must not exceed {settings.CHAT_MESSAGE_MAX_LENGTH} characters."
                    })
                    continue

                if len(attachment_ids) > settings.MAX_ATTACHMENTS_PER_MESSAGE:
                    await websocket.send_json({
                        "type": "error",
                        "message": f"A message can have at most {settings.MAX_ATTACHMENTS_PER_MESSAGE} attachments."
                    })
                    continue

                # Persist message and associate verified attachments in MongoDB
                persisted = persist_message(db, room_id, user_id, content, attachment_ids=attachment_ids)

                from app.services.chat_service import format_attachment_dict
                attachments_payload = [
                    format_attachment_dict(att)
                    for att in persisted.attachments
                    if not att.is_deleted
                ]

                sender_avatar = u.profile.avatar if (u and u.profile) else avatar

                # Broadcast to room participants (skipping users who blocked sender)
                await manager.broadcast_to_room(
                    room_id,
                    {
                        "type": "new_message",
                        "id": persisted.id,
                        "room_id": room_id,
                        "user_id": user_id,
                        "username": username,
                        "avatar": sender_avatar,
                        "content": persisted.content,
                        "attachments": attachments_payload,
                        "reactions": [],
                        "created_at": persisted.created_at.isoformat()
                    },
                    sender_id=user_id,
                    db=db
                )

            finally:
                db.close()

    except WebSocketDisconnect:
        manager.disconnect(websocket)
        # Broadcast updated participant count
        await manager.broadcast_to_room(room_id, {
            "type": "system",
            "message": f"{username} left the room",
            "online_count": manager.get_room_online_count(room_id)
        })
    except Exception as e:
        manager.disconnect(websocket)
