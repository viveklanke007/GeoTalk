from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models.user import User
from app.models.room import Room, RoomMember
from app.models.moderation import Report, Restriction, Block
from app.schemas.moderation import (
    ReportCreateRequest,
    ReportResponse,
    ModeratorReportDetailResponse,
    RestrictionCreateRequest,
    RestrictionResponse,
    RestrictionLiftRequest,
    AppealCreateRequest,
    AppealReviewRequest,
    BlockCreateRequest,
    BlockResponse
)
from app.services.moderation_service import (
    submit_report,
    soft_delete_message,
    apply_restriction,
    lift_restriction,
    submit_appeal,
    review_appeal,
    block_user,
    unblock_user,
    get_user_active_restrictions,
    get_room_reports
)
from app.websocket.chat import manager

router = APIRouter(tags=["Moderation & Reports"])


def format_restriction_response(r: Restriction) -> dict:
    username = r.user.profile.username if r.user and r.user.profile else "Unknown"
    return {
        "id": r.id,
        "user_id": r.user_id,
        "username": username,
        "room_id": r.room_id,
        "restriction_type": r.restriction_type.value if hasattr(r.restriction_type, "value") else str(r.restriction_type),
        "reason": r.reason,
        "unique_reporter_count": r.unique_reporter_count,
        "coordination_score": r.coordination_score,
        "is_active": r.is_active,
        "starts_at": r.starts_at,
        "expires_at": r.expires_at,
        "appeal_status": r.appeal_status.value if hasattr(r.appeal_status, "value") else str(r.appeal_status),
        "appeal_reason": r.appeal_reason,
        "appealed_at": r.appealed_at,
    }


def format_report_response(r: Report, include_reporter: bool = False) -> dict:
    reported_username = r.reported_user.profile.username if r.reported_user and r.reported_user.profile else "Unknown"
    data = {
        "id": r.id,
        "room_id": r.room_id,
        "reported_user_id": r.reported_user_id,
        "reported_username": reported_username,
        "message_id": r.message_id,
        "reason_category": r.reason_category.value if hasattr(r.reason_category, "value") else str(r.reason_category),
        "explanation": r.explanation,
        "status": r.status.value if hasattr(r.status, "value") else str(r.status),
        "evidence_context": r.evidence_context,
        "created_at": r.created_at,
    }
    if include_reporter:
        data["reporter_id"] = r.reporter_id
        data["reporter_username"] = r.reporter.profile.username if r.reporter and r.reporter.profile else "Unknown"
    return data


# --- 1. Reports ---

@router.post(
    "/api/rooms/{room_id}/reports",
    response_model=ReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a moderation report"
)
def create_report(
    room_id: int,
    request: ReportCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Submits a report for abusive or violating behavior in a room."""
    report = submit_report(
        db=db,
        reporter=current_user,
        room_id=room_id,
        reported_user_id=request.reported_user_id,
        reason_category=request.reason_category,
        message_id=request.message_id,
        explanation=request.explanation
    )
    return format_report_response(report, include_reporter=False)


@router.post(
    "/api/moderation/reports",
    response_model=ReportResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a moderation report (alias)"
)
def create_report_alias(
    request: ReportCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Submits a report for abusive or violating behavior in a room via /api/moderation/reports."""
    if not request.room_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="room_id is required."
        )
    report = submit_report(
        db=db,
        reporter=current_user,
        room_id=request.room_id,
        reported_user_id=request.reported_user_id,
        reason_category=request.reason_category,
        message_id=request.message_id,
        explanation=request.explanation
    )
    return format_report_response(report, include_reporter=False)


@router.get(
    "/api/moderation/rooms/{room_id}/reports",
    response_model=List[ModeratorReportDetailResponse],
    summary="List reports for a room (Room creator or admin)"
)
def list_room_reports(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Returns reports for review by room creator or administrator."""
    reports = get_room_reports(db, room_id, current_user)
    return [format_report_response(r, include_reporter=True) for r in reports]


# --- 2. Soft-delete Message ---

@router.post(
    "/api/moderation/messages/{message_id}/delete",
    summary="Soft-delete a message (Author, room creator, or admin)"
)
async def delete_violating_message(
    message_id: int,
    reason: str = Query("Violating community standards", max_length=255),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Soft deletes a message. Broadcasts message_deleted over WebSocket."""
    msg = soft_delete_message(db, message_id, current_user, reason)

    # Broadcast message deletion to room
    try:
        await manager.broadcast_to_room(msg.room_id, {
            "type": "message_deleted",
            "message_id": msg.id,
            "room_id": msg.room_id
        })
    except Exception:
        pass

    return {"detail": "Message deleted successfully.", "message_id": msg.id}


# --- 3. Restrictions ---

@router.post(
    "/api/moderation/restrictions",
    response_model=RestrictionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Manually apply a temporary restriction (Room creator or admin)"
)
async def create_restriction(
    request: RestrictionCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Applies a temporary restriction to a user and broadcasts events to the room."""
    restriction = apply_restriction(
        db=db,
        moderator=current_user,
        target_user_id=request.user_id,
        reason=request.reason,
        room_id=request.room_id,
        restriction_type=request.restriction_type,
        duration_minutes=request.duration_minutes
    )

    if request.room_id:
        target_user = db.query(User).filter(User.id == request.user_id).first()
        target_username = target_user.profile.username if target_user and target_user.profile else "Someone"
        try:
            # 1. Broadcast user_restricted event (triggers read-only mode & countdown on target client)
            await manager.broadcast_to_room(request.room_id, {
                "type": "user_restricted",
                "user_id": restriction.user_id,
                "username": target_username,
                "room_id": request.room_id,
                "reason": restriction.reason,
                "duration_minutes": request.duration_minutes,
                "starts_at": restriction.starts_at.isoformat() if restriction.starts_at else None,
                "expires_at": restriction.expires_at.isoformat() if restriction.expires_at else None,
            })
            # 2. Broadcast system announcement so everyone sees that this user is restricted
            await manager.broadcast_to_room(request.room_id, {
                "type": "system",
                "subtype": "user_restricted",
                "target_user_id": restriction.user_id,
                "target_username": target_username,
                "message": f"🛡️ @{target_username} was placed in read-only mode for {request.duration_minutes} minutes by the host. Reason: {restriction.reason}",
                "self_message": f"🛡️ You were placed in read-only mode for {request.duration_minutes} minutes by the host. Reason: {restriction.reason}",
                "room_id": request.room_id
            })
        except Exception:
            pass

    return format_restriction_response(restriction)


@router.post(
    "/api/moderation/restrictions/{restriction_id}/lift",
    response_model=RestrictionResponse,
    summary="Lift an active restriction (Room creator or admin)"
)
def lift_active_restriction(
    restriction_id: int,
    request: RestrictionLiftRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Lifts an active restriction early with an explanation."""
    restriction = lift_restriction(
        db=db,
        restriction_id=restriction_id,
        moderator=current_user,
        reason=request.reason
    )
    return format_restriction_response(restriction)


@router.get(
    "/api/moderation/my-restrictions",
    response_model=List[RestrictionResponse],
    summary="Get current user's active restrictions"
)
def get_my_restrictions(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Returns active unexpired restrictions for the calling user."""
    restrictions = get_user_active_restrictions(db, current_user.id)
    return [format_restriction_response(r) for r in restrictions]


# --- 4. Appeals ---

@router.post(
    "/api/moderation/restrictions/{restriction_id}/appeal",
    response_model=RestrictionResponse,
    summary="Submit an appeal against an active restriction"
)
def submit_restriction_appeal(
    restriction_id: int,
    request: AppealCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Allows restricted user to submit an appeal."""
    restriction = submit_appeal(
        db=db,
        user=current_user,
        restriction_id=restriction_id,
        appeal_reason=request.reason
    )
    return format_restriction_response(restriction)


@router.post(
    "/api/moderation/restrictions/{restriction_id}/review-appeal",
    response_model=RestrictionResponse,
    summary="Review a submitted appeal (Room creator or admin)"
)
def review_restriction_appeal(
    restriction_id: int,
    request: AppealReviewRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Approves or rejects an appeal."""
    restriction = review_appeal(
        db=db,
        restriction_id=restriction_id,
        reviewer=current_user,
        approve=request.approve,
        review_notes=request.review_notes
    )
    return format_restriction_response(restriction)


# --- 5. User Blocks ---

@router.post(
    "/api/users/{user_id}/block",
    response_model=BlockResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Block a user"
)
def block_target_user(
    user_id: int,
    room_id: Optional[int] = Query(None, description="Optional room scope"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Blocks a user so their messages are hidden from the blocker."""
    block = block_user(
        db=db,
        blocker=current_user,
        blocked_id=user_id,
        room_id=room_id
    )
    target = db.query(User).filter(User.id == user_id).first()
    blocked_username = target.profile.username if target and target.profile else "Unknown"

    return {
        "id": block.id,
        "blocker_id": block.blocker_id,
        "blocked_id": block.blocked_id,
        "blocked_username": blocked_username,
        "room_id": block.room_id,
        "created_at": block.created_at
    }


@router.post(
    "/api/users/{user_id}/unblock",
    summary="Unblock a user"
)
def unblock_target_user(
    user_id: int,
    room_id: Optional[int] = Query(None, description="Optional room scope"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Removes a block on a user."""
    removed = unblock_user(
        db=db,
        blocker=current_user,
        blocked_id=user_id,
        room_id=room_id
    )
    if not removed:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Block not found."
        )
    return {"detail": "User unblocked successfully.", "blocked_id": user_id}


@router.get(
    "/api/users/my-blocks",
    response_model=List[BlockResponse],
    summary="List all users blocked by the caller"
)
def list_my_blocks(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Retrieves all blocks created by the current user."""
    blocks = db.query(Block).filter(Block.blocker_id == current_user.id).all()
    results = []
    for b in blocks:
        target = db.query(User).filter(User.id == b.blocked_id).first()
        blocked_username = target.profile.username if target and target.profile else "Unknown"
        results.append({
            "id": b.id,
            "blocker_id": b.blocker_id,
            "blocked_id": b.blocked_id,
            "blocked_username": blocked_username,
            "room_id": b.room_id,
            "created_at": b.created_at
        })
    return results
