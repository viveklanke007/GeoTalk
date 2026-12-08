import json
from datetime import datetime, timezone, timedelta
from typing import List, Optional, Tuple, Dict, Any
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func, or_, and_

from app.models.moderation import (
    Report, ReportReason, ReportStatus,
    Restriction, RestrictionType, AppealStatus,
    Block, ModerationAction
)
from app.models.message import Message
from app.models.room import Room, RoomStatus
from app.models.user import User


def ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def compute_coordination_score(reporters: List[User], report_times: List[datetime]) -> float:
    """
    Computes an anti-coordination heuristic score in [0.0, 1.0].
    Flags burst reports or accounts created in close temporal proximity.
    """
    if len(reporters) < 2:
        return 0.0

    score = 0.0

    # 1. Account creation proximity
    created_timestamps = [
        ensure_utc(u.created_at).timestamp() for u in reporters if u and u.created_at
    ]
    if len(created_timestamps) >= 2:
        span_seconds = max(created_timestamps) - min(created_timestamps)
        if span_seconds < 300:  # Created within 5 minutes
            score += 0.5
        elif span_seconds < 1800:  # Created within 30 minutes
            score += 0.25

    # 2. Report submission burst
    sub_timestamps = [
        ensure_utc(t).timestamp() for t in report_times if t
    ]
    if len(sub_timestamps) >= 2:
        sub_span = max(sub_timestamps) - min(sub_timestamps)
        if sub_span <= 5.0:  # Filed within 5 seconds of each other
            score += 0.4
        elif sub_span <= 30.0:  # Filed within 30 seconds
            score += 0.2

    return min(1.0, round(score, 2))


def evaluate_auto_moderation_threshold(db: Session, room_id: int, reported_user_id: int) -> Optional[Restriction]:
    """
    Checks if >= 3 distinct eligible reporters reported this user in this room.
    Applies automated 15-minute read-only restriction unless coordination score >= 0.7.
    """
    now = datetime.now(timezone.utc)
    one_hour_ago = now - timedelta(hours=1)

    recent_reports = (
        db.query(Report)
        .filter(
            Report.room_id == room_id,
            Report.reported_user_id == reported_user_id,
            Report.created_at >= one_hour_ago,
            Report.status.in_([ReportStatus.PENDING, ReportStatus.AUTO_RESTRICTED])
        )
        .all()
    )

    # Distinct reporters
    unique_reporter_map: Dict[int, User] = {}
    report_times: List[datetime] = []
    for r in recent_reports:
        if r.reporter_id not in unique_reporter_map:
            unique_reporter_map[r.reporter_id] = r.reporter
        report_times.append(r.created_at)

    unique_reporter_count = len(unique_reporter_map)
    if unique_reporter_count < 3:
        return None

    # Compute coordination score
    coordination = compute_coordination_score(list(unique_reporter_map.values()), report_times)

    if coordination >= 0.7:
        # High suspected coordination: flag for human review rather than automatic punishment
        action = ModerationAction(
            action_type="SUSPECTED_COORDINATION_FLAG",
            target_user_id=reported_user_id,
            room_id=room_id,
            moderator_id=None,
            reason="High coordination score detected among reporting users; routed to human review.",
            details=f"Reporter count: {unique_reporter_count}, Coordination score: {coordination}"
        )
        db.add(action)
        db.commit()
        return None

    # Check if user already has an active restriction in this room
    existing_restriction = db.query(Restriction).filter(
        Restriction.user_id == reported_user_id,
        Restriction.is_active == True,
        Restriction.expires_at > now,
        or_(Restriction.room_id == room_id, Restriction.room_id.is_(None))
    ).first()

    if existing_restriction:
        return existing_restriction

    # Apply 15-minute temporary read-only restriction
    expires_at = now + timedelta(minutes=15)
    restriction = Restriction(
        user_id=reported_user_id,
        room_id=room_id,
        restriction_type=RestrictionType.READ_ONLY,
        reason="Automated 15-minute read-only restriction triggered by distinct report threshold.",
        unique_reporter_count=unique_reporter_count,
        coordination_score=coordination,
        is_active=True,
        starts_at=now,
        expires_at=expires_at,
        appeal_status=AppealStatus.NONE
    )
    db.add(restriction)
    db.flush()

    # Update reports to AUTO_RESTRICTED
    for r in recent_reports:
        r.status = ReportStatus.AUTO_RESTRICTED

    # Audit log
    audit_action = ModerationAction(
        action_type="AUTO_RESTRICTION",
        target_user_id=reported_user_id,
        room_id=room_id,
        moderator_id=None,
        restriction_id=restriction.id,
        reason="Automated 15-minute temporary read-only restriction triggered by 3+ distinct reports.",
        details=f"Distinct reporters: {unique_reporter_count}, Coordination: {coordination}"
    )
    db.add(audit_action)
    db.commit()
    db.refresh(restriction)
    return restriction


def submit_report(
    db: Session,
    reporter: User,
    room_id: int,
    reported_user_id: int,
    reason_category: ReportReason,
    message_id: Optional[int] = None,
    explanation: Optional[str] = None
) -> Report:
    """Submits a report with duplicate prevention, self-report check, rate limiting, and threshold evaluation."""
    if reporter.id == reported_user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot report yourself."
        )

    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")

    target_user = db.query(User).filter(User.id == reported_user_id).first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reported user not found.")

    # Rate limiting: max 5 reports per minute per reporter
    one_min_ago = datetime.now(timezone.utc) - timedelta(minutes=1)
    recent_reporter_count = (
        db.query(func.count(Report.id))
        .filter(Report.reporter_id == reporter.id, Report.created_at >= one_min_ago)
        .scalar()
    )
    if recent_reporter_count >= 5:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many reports submitted. Please wait before submitting another report."
        )

    # Check duplicate report
    existing = db.query(Report).filter(
        Report.room_id == room_id,
        Report.reporter_id == reporter.id,
        Report.reported_user_id == reported_user_id,
        Report.message_id == message_id
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You have already submitted a report for this user/message in this room."
        )

    evidence_context = None
    if message_id:
        msg = db.query(Message).filter(Message.id == message_id, Message.room_id == room_id).first()
        if not msg:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found in this room.")
        if msg.user_id != reported_user_id:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Message does not belong to the reported user.")
        evidence_context = json.dumps({
            "message_id": msg.id,
            "message_content": msg.content,
            "message_created_at": msg.created_at.isoformat() if msg.created_at else None
        })

    report = Report(
        room_id=room_id,
        reporter_id=reporter.id,
        reported_user_id=reported_user_id,
        message_id=message_id,
        reason_category=reason_category,
        explanation=explanation.strip() if explanation else None,
        status=ReportStatus.PENDING,
        evidence_context=evidence_context,
        created_at=datetime.now(timezone.utc)
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    # Check automated threshold
    evaluate_auto_moderation_threshold(db, room_id, reported_user_id)

    return report


def soft_delete_message(
    db: Session,
    message_id: int,
    moderator: User,
    reason: str = "Violating community standards"
) -> Message:
    """Soft deletes a message while preserving auditability."""
    msg = db.query(Message).filter(Message.id == message_id).first()
    if not msg:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")

    room = db.query(Room).filter(Room.id == msg.room_id).first()
    is_room_creator = room and room.creator_id == moderator.id
    is_author = msg.user_id == moderator.id

    if not (is_room_creator or moderator.is_admin or is_author):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to delete this message."
        )

    msg.is_deleted = True
    msg.deleted_by_id = moderator.id
    msg.deleted_at = datetime.now(timezone.utc)

    # Safely clean up associated media attachments and files
    if hasattr(msg, "attachments") and msg.attachments:
        from app.services.media_service import delete_attachment_files
        for att in msg.attachments:
            att.is_deleted = True
            try:
                delete_attachment_files(att)
            except Exception:
                pass

    # Audit log
    audit_action = ModerationAction(
        action_type="MESSAGE_SOFT_DELETE",
        target_user_id=msg.user_id,
        room_id=msg.room_id,
        moderator_id=moderator.id,
        reason=reason,
        details=f"Message ID {msg.id} soft deleted."
    )
    db.add(audit_action)
    db.commit()
    db.refresh(msg)
    return msg


def apply_restriction(
    db: Session,
    moderator: User,
    target_user_id: int,
    reason: Optional[str] = None,
    room_id: Optional[int] = None,
    restriction_type: RestrictionType = RestrictionType.READ_ONLY,
    duration_minutes: int = 15
) -> Restriction:
    """Manually applies a temporary restriction by room creator or admin."""
    if moderator.id == target_user_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot restrict yourself.")

    target_user = db.query(User).filter(User.id == target_user_id).first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Target user not found.")

    if target_user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cannot restrict an administrator.")

    if room_id:
        room = db.query(Room).filter(Room.id == room_id).first()
        if not room:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")
        if not (room.creator_id == moderator.id or moderator.is_admin):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only room creator or admin can restrict in this room.")
    else:
        if not moderator.is_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only system administrators can apply global restrictions.")

    clean_reason = (reason or "").strip()
    if not clean_reason:
        clean_reason = "Violating discussion guidelines"

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(minutes=duration_minutes)

    # Deactivate any previous active restrictions for this user in this room
    if room_id:
        existing_actives = db.query(Restriction).filter(
            Restriction.user_id == target_user_id,
            Restriction.room_id == room_id,
            Restriction.is_active == True
        ).all()
        for ex in existing_actives:
            ex.is_active = False

        # Invalidate/resolve all previous pending reports against this user in this room
        # so host cannot restrict the user repeatedly for the same past reports.
        prior_pending_reports = db.query(Report).filter(
            Report.reported_user_id == target_user_id,
            Report.room_id == room_id,
            Report.status == ReportStatus.PENDING
        ).all()
        for r in prior_pending_reports:
            r.status = ReportStatus.RESOLVED

    restriction = Restriction(
        user_id=target_user_id,
        room_id=room_id,
        restriction_type=restriction_type,
        reason=clean_reason,
        unique_reporter_count=0,
        coordination_score=0.0,
        is_active=True,
        starts_at=now,
        expires_at=expires_at,
        appeal_status=AppealStatus.NONE
    )
    db.add(restriction)
    db.flush()

    audit_action = ModerationAction(
        action_type="MANUAL_RESTRICTION",
        target_user_id=target_user_id,
        room_id=room_id,
        moderator_id=moderator.id,
        restriction_id=restriction.id,
        reason=clean_reason,
        details=f"Type: {restriction_type.value}, Duration: {duration_minutes}m"
    )
    db.add(audit_action)
    db.commit()
    db.refresh(restriction)
    return restriction


def lift_restriction(
    db: Session,
    restriction_id: int,
    moderator: User,
    reason: str
) -> Restriction:
    """Manually lifts an active restriction early."""
    restriction = db.query(Restriction).filter(Restriction.id == restriction_id).first()
    if not restriction:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restriction not found.")

    if not restriction.is_active:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Restriction is already inactive.")

    if restriction.room_id:
        room = db.query(Room).filter(Room.id == restriction.room_id).first()
        if not (room and room.creator_id == moderator.id or moderator.is_admin):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only room creator or admin can lift this restriction.")
    else:
        if not moderator.is_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only admin can lift global restrictions.")

    restriction.is_active = False

    audit_action = ModerationAction(
        action_type="LIFT_RESTRICTION",
        target_user_id=restriction.user_id,
        room_id=restriction.room_id,
        moderator_id=moderator.id,
        restriction_id=restriction.id,
        reason=reason.strip(),
        details="Restriction manually lifted early."
    )
    db.add(audit_action)
    db.commit()
    db.refresh(restriction)
    return restriction


def submit_appeal(
    db: Session,
    user: User,
    restriction_id: int,
    appeal_reason: str
) -> Restriction:
    """Allows a restricted user to submit an appeal."""
    restriction = db.query(Restriction).filter(Restriction.id == restriction_id).first()
    if not restriction:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restriction not found.")

    if restriction.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only appeal your own restrictions.")

    if not restriction.is_active or ensure_utc(restriction.expires_at) <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot appeal an inactive or expired restriction.")

    if restriction.appeal_status in [AppealStatus.SUBMITTED, AppealStatus.APPROVED]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="An appeal has already been submitted for this restriction.")

    restriction.appeal_status = AppealStatus.SUBMITTED
    restriction.appeal_reason = appeal_reason.strip()
    restriction.appealed_at = datetime.now(timezone.utc)

    audit_action = ModerationAction(
        action_type="APPEAL_SUBMITTED",
        target_user_id=user.id,
        room_id=restriction.room_id,
        moderator_id=None,
        restriction_id=restriction.id,
        reason=appeal_reason.strip(),
        details="User submitted appeal."
    )
    db.add(audit_action)
    db.commit()
    db.refresh(restriction)
    return restriction


def review_appeal(
    db: Session,
    restriction_id: int,
    reviewer: User,
    approve: bool,
    review_notes: Optional[str] = None
) -> Restriction:
    """Allows a moderator to approve or reject a submitted appeal."""
    restriction = db.query(Restriction).filter(Restriction.id == restriction_id).first()
    if not restriction:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restriction not found.")

    if restriction.appeal_status != AppealStatus.SUBMITTED:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No pending appeal to review.")

    if restriction.room_id:
        room = db.query(Room).filter(Room.id == restriction.room_id).first()
        if not (room and room.creator_id == reviewer.id or reviewer.is_admin):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied to review this appeal.")
    else:
        if not reviewer.is_admin:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Permission denied to review global restriction appeal.")

    now = datetime.now(timezone.utc)
    restriction.reviewed_by_id = reviewer.id
    restriction.reviewed_at = now
    restriction.review_notes = review_notes.strip() if review_notes else None

    if approve:
        restriction.appeal_status = AppealStatus.APPROVED
        restriction.is_active = False  # Lift restriction immediately
        action_type = "APPEAL_APPROVED"
        reason = "Appeal approved by moderator. Restriction lifted."
    else:
        restriction.appeal_status = AppealStatus.REJECTED
        action_type = "APPEAL_REJECTED"
        reason = "Appeal rejected by moderator. Restriction upheld."

    audit_action = ModerationAction(
        action_type=action_type,
        target_user_id=restriction.user_id,
        room_id=restriction.room_id,
        moderator_id=reviewer.id,
        restriction_id=restriction.id,
        reason=reason,
        details=review_notes
    )
    db.add(audit_action)
    db.commit()
    db.refresh(restriction)
    return restriction


def block_user(
    db: Session,
    blocker: User,
    blocked_id: int,
    room_id: Optional[int] = None
) -> Block:
    """Blocks another user so the blocker does not see their messages."""
    if blocker.id == blocked_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="You cannot block yourself.")

    target_user = db.query(User).filter(User.id == blocked_id).first()
    if not target_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User to block not found.")

    existing = db.query(Block).filter(
        Block.blocker_id == blocker.id,
        Block.blocked_id == blocked_id,
        Block.room_id == room_id
    ).first()
    if existing:
        return existing

    block = Block(
        blocker_id=blocker.id,
        blocked_id=blocked_id,
        room_id=room_id,
        created_at=datetime.now(timezone.utc)
    )
    db.add(block)
    db.commit()
    db.refresh(block)
    return block


def unblock_user(
    db: Session,
    blocker: User,
    blocked_id: int,
    room_id: Optional[int] = None
) -> bool:
    """Unblocks a user."""
    query = db.query(Block).filter(
        Block.blocker_id == blocker.id,
        Block.blocked_id == blocked_id
    )
    if room_id:
        query = query.filter(Block.room_id == room_id)

    block = query.first()
    if not block:
        return False

    db.delete(block)
    db.commit()
    return True


def get_user_blocked_ids(db: Session, blocker_id: int, room_id: Optional[int] = None) -> List[int]:
    """Returns list of user IDs blocked by this user."""
    query = db.query(Block.blocked_id).filter(Block.blocker_id == blocker_id)
    if room_id:
        query = query.filter(or_(Block.room_id == room_id, Block.room_id.is_(None)))
    rows = query.all()
    return [r[0] for r in rows]


def get_user_active_restrictions(db: Session, user_id: int) -> List[Restriction]:
    """Retrieves all active unexpired restrictions for a user."""
    now = datetime.now(timezone.utc)
    return (
        db.query(Restriction)
        .filter(
            Restriction.user_id == user_id,
            Restriction.is_active == True,
            Restriction.expires_at > now
        )
        .order_by(Restriction.created_at.desc() if hasattr(Restriction, "created_at") else Restriction.starts_at.desc())
        .all()
    )


def get_room_reports(db: Session, room_id: int, moderator: User) -> List[Report]:
    """Retrieves all reports for a room (accessible to room creator or admin)."""
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")

    if not (room.creator_id == moderator.id or moderator.is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view moderation reports for this room."
        )

    return (
        db.query(Report)
        .filter(Report.room_id == room_id)
        .order_by(Report.created_at.desc())
        .all()
    )
