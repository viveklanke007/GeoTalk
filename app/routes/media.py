import os
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import or_, and_

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, verify_csrf_token
from app.models.user import User
from app.models.room import Room, RoomMember, RoomStatus
from app.models.message import Message, MessageAttachment
from app.models.moderation import Block
from app.services.chat_service import is_user_subject_to_read_only
from app.services.expiry_service import check_and_update_room_expiry
from app.services.media_service import (
    get_file_extension,
    sanitize_filename,
    detect_and_validate_signature,
    validate_file_size,
    process_image,
    save_attachment_file,
    delete_attachment_files,
    MIME_TYPE_MAP
)

router = APIRouter(tags=["Rich Media & Attachments"])
settings = get_settings()


@router.post(
    "/api/rooms/{room_id}/attachments",
    summary="Upload media attachments for a room discussion message",
    dependencies=[Depends(verify_csrf_token)]
)
async def upload_room_attachments(
    room_id: int,
    files: List[UploadFile] = File(...),
    is_voice: bool = Form(False),
    duration: Optional[float] = Form(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Validates and stores rich media attachments (images, video, audio, voice, docs)
    associated with an active room discussion.
    """
    if not files:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No files uploaded."
        )

    if len(files) > settings.MAX_ATTACHMENTS_PER_MESSAGE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Exceeded maximum limit of {settings.MAX_ATTACHMENTS_PER_MESSAGE} attachments per message."
        )

    # 1. Room existence and status check
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")

    if check_and_update_room_expiry(room, db) or room.status != RoomStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Room has expired or is closed.")

    # 2. Membership & geofence eligibility check
    member = db.query(RoomMember).filter_by(
        room_id=room_id,
        user_id=current_user.id,
        is_active=True
    ).first()
    if not member:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Active room membership required.")

    if not member.is_in_zone:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You are currently outside the room zone.")

    # 3. Moderation restriction check (read-only users cannot upload media)
    if is_user_subject_to_read_only(db, current_user.id, room_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are currently in read-only mode and cannot send media attachments."
        )

    saved_attachments = []
    created_records = []

    try:
        for f in files:
            raw_filename = f.filename or "attachment"
            ext = get_file_extension(raw_filename)
            safe_name = sanitize_filename(raw_filename)

            # Validate extension against allowlist
            if ext not in settings.allowed_all_media_exts:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"File extension '.{ext}' is not supported. Uploads of executables, scripts, SVGs, or macro documents are rejected."
                )

            # Stream read file in memory with size cap
            file_bytes = await f.read()
            if not file_bytes:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"File '{safe_name}' is empty.")

            # Validate magic bytes and structural signature
            is_valid, detected_category, detected_mime = detect_and_validate_signature(file_bytes, ext)
            if not is_valid:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Security rejection: File content signature for '{safe_name}' does not match declared type or is invalid."
                )

            # If client claimed it's voice recording
            if is_voice:
                if detected_category not in ("AUDIO", "VIDEO"):  # webm can be categorized as audio/video
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Invalid audio format for voice recording."
                    )
                detected_category = "VOICE"
                if ext in ("webm", "weba") or detected_mime == "video/webm":
                    detected_mime = "audio/webm"
                elif ext in ("ogg",):
                    detected_mime = "audio/ogg"
                elif ext in ("mp4", "m4a", "aac"):
                    detected_mime = "audio/mp4"

            # Validate size against category limits
            ok_size, size_err = validate_file_size(len(file_bytes), detected_category, is_voice=is_voice)
            if not ok_size:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=size_err)

            # Image decoding and dimension inspection
            width, height, thumbnail_bytes = None, None, None
            if detected_category == "IMAGE":
                try:
                    width, height, thumbnail_bytes = process_image(file_bytes, ext)
                except ValueError as ve:
                    raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))

            # Save file to storage outside static directory
            storage_name, file_path, thumb_name = save_attachment_file(file_bytes, ext, thumbnail_bytes)

            duration_val = round(duration, 1) if (duration and duration > 0) else None

            # Create database record
            attachment = MessageAttachment(
                message_id=None,
                room_id=room_id,
                uploader_id=current_user.id,
                media_type=detected_category,
                content_type=detected_mime,
                original_filename=safe_name,
                storage_filename=storage_name,
                file_path=file_path,
                thumbnail_filename=thumb_name,
                file_size=len(file_bytes),
                width=width,
                height=height,
                duration_seconds=duration_val,
                is_deleted=False
            )
            db.add(attachment)
            db.flush()
            created_records.append(attachment)

            saved_attachments.append({
                "id": attachment.id,
                "media_type": attachment.media_type,
                "content_type": attachment.content_type,
                "original_filename": attachment.original_filename,
                "file_size": attachment.file_size,
                "width": attachment.width,
                "height": attachment.height,
                "duration_seconds": attachment.duration_seconds,
                "url": f"/api/attachments/{attachment.id}",
                "download_url": f"/api/attachments/{attachment.id}/download",
                "thumbnail_url": f"/api/attachments/{attachment.id}/thumbnail" if thumb_name else None
            })

        db.commit()
        return {
            "room_id": room_id,
            "count": len(saved_attachments),
            "attachments": saved_attachments
        }

    except HTTPException:
        db.rollback()
        # Clean up any files that were written to disk during this failed request
        for att in created_records:
            delete_attachment_files(att)
        raise
    except Exception as exc:
        db.rollback()
        for att in created_records:
            delete_attachment_files(att)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"An unexpected error occurred while processing attachment: {str(exc)}"
        )


def _get_authorized_attachment(
    attachment_id: int,
    current_user: User,
    db: Session
) -> MessageAttachment:
    """Verifies existence, room state, membership, and blocking access rules."""
    att = db.query(MessageAttachment).filter(
        MessageAttachment.id == attachment_id,
        MessageAttachment.is_deleted == False
    ).first()

    if not att:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment not found.")

    if att.message and att.message.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message has been deleted.")

    # Verify room status
    room = db.query(Room).filter(Room.id == att.room_id).first()
    if not room or room.status != RoomStatus.ACTIVE:
        if room and check_and_update_room_expiry(room, db):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room discussion has expired.")
        if not room or room.status != RoomStatus.ACTIVE:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room is no longer active.")

    # Verify user membership in the room (or room creator / admin)
    member = db.query(RoomMember).filter_by(
        room_id=att.room_id,
        user_id=current_user.id
    ).first()
    if not member and room.creator_id != current_user.id and not current_user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied: Room membership required.")

    # Verify user is not blocked from or by the uploader
    if current_user.id != att.uploader_id:
        blocked = db.query(Block).filter(
            or_(
                and_(Block.blocker_id == current_user.id, Block.blocked_id == att.uploader_id),
                and_(Block.blocker_id == att.uploader_id, Block.blocked_id == current_user.id)
            ),
            or_(Block.room_id == att.room_id, Block.room_id.is_(None))
        ).first()
        if blocked:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Content unavailable due to blocking.")

    # Verify physical file exists on disk
    if not os.path.exists(att.file_path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attachment file not found on storage.")

    return att


@router.get(
    "/api/attachments/{attachment_id}",
    summary="View/Stream authorized media attachment (inline)"
)
def get_attachment_preview(
    attachment_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Streams authorized media for inline playback/preview."""
    att = _get_authorized_attachment(attachment_id, current_user, db)

    # Documents are served as attachments by default; visual/audio media served inline
    disposition = "inline" if att.media_type in ("IMAGE", "VIDEO", "AUDIO", "VOICE", "STICKER") else "attachment"

    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600",
        "Accept-Ranges": "bytes"
    }

    media_type = att.content_type
    if att.media_type == "VOICE" and media_type == "video/webm":
        media_type = "audio/webm"

    return FileResponse(
        path=os.path.abspath(att.file_path),
        media_type=media_type,
        filename=att.original_filename,
        content_disposition_type=disposition,
        headers=headers
    )


@router.get(
    "/api/attachments/{attachment_id}/download",
    summary="Download authorized media attachment"
)
def download_attachment(
    attachment_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Forces file download with attachment Content-Disposition header."""
    att = _get_authorized_attachment(attachment_id, current_user, db)

    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=3600"
    }

    return FileResponse(
        path=os.path.abspath(att.file_path),
        media_type=att.content_type,
        filename=att.original_filename,
        content_disposition_type="attachment",
        headers=headers
    )


@router.get(
    "/api/attachments/{attachment_id}/thumbnail",
    summary="Get optimized image thumbnail"
)
def get_attachment_thumbnail(
    attachment_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Serves generated thumbnail for image attachments."""
    att = _get_authorized_attachment(attachment_id, current_user, db)

    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=86400"
    }

    if att.thumbnail_filename:
        thumb_path = os.path.join(settings.MEDIA_UPLOAD_DIR, "thumbnails", att.thumbnail_filename)
        if os.path.exists(thumb_path):
            thumb_mime = "image/webp" if att.thumbnail_filename.endswith(".webp") else "image/jpeg"
            return FileResponse(
                path=os.path.abspath(thumb_path),
                media_type=thumb_mime,
                content_disposition_type="inline",
                headers=headers
            )

    # Fallback to main image
    return FileResponse(
        path=os.path.abspath(att.file_path),
        media_type=att.content_type,
        content_disposition_type="inline",
        headers=headers
    )


@router.get(
    "/api/stickers",
    summary="Get built-in sticker packs and catalog"
)
def list_stickers():
    """Returns categorized collection of built-in ZoneTalk stickers."""
    return {
        "packs": [
            {
                "id": "reactions",
                "name": "Reactions",
                "stickers": [
                    {"id": "thumbs_up", "name": "Thumbs Up", "url": "/static/stickers/zt_thumbs_up.svg"},
                    {"id": "fire", "name": "Fire", "url": "/static/stickers/zt_fire.svg"},
                    {"id": "heart", "name": "Heart", "url": "/static/stickers/zt_heart.svg"},
                    {"id": "party", "name": "Party", "url": "/static/stickers/zt_party.svg"},
                    {"id": "mind_blown", "name": "Mind Blown", "url": "/static/stickers/zt_mind_blown.svg"},
                ]
            },
            {
                "id": "mascot",
                "name": "ZoneTalk Mascot",
                "stickers": [
                    {"id": "robot_hello", "name": "Hello", "url": "/static/stickers/zt_robot_hello.svg"},
                    {"id": "robot_think", "name": "Thinking", "url": "/static/stickers/zt_robot_think.svg"},
                    {"id": "robot_happy", "name": "Happy", "url": "/static/stickers/zt_robot_happy.svg"},
                    {"id": "robot_cool", "name": "Cool", "url": "/static/stickers/zt_robot_cool.svg"},
                ]
            },
            {
                "id": "campus",
                "name": "Campus Life",
                "stickers": [
                    {"id": "coffee", "name": "Coffee Break", "url": "/static/stickers/zt_coffee.svg"},
                    {"id": "study", "name": "Studying", "url": "/static/stickers/zt_study.svg"},
                    {"id": "laptop", "name": "Coding / Work", "url": "/static/stickers/zt_laptop.svg"},
                    {"id": "geopin", "name": "Location Pin", "url": "/static/stickers/zt_geopin.svg"},
                ]
            }
        ]
    }
