from datetime import datetime, timezone
from typing import List, Optional, Dict, Any
from fastapi import HTTPException, status
from sqlalchemy.orm import Session
from sqlalchemy import func

from app.models.poll import Poll, PollOption, PollVote
from app.models.room import Room, RoomStatus
from app.models.user import User
from app.services.chat_service import is_user_subject_to_read_only
from app.services.expiry_service import check_and_update_room_expiry


def format_poll_response(poll: Poll, db: Session, current_user_id: Optional[int] = None) -> Dict[str, Any]:
    """Helper to format poll and its options with aggregate vote tallies and private user vote."""
    # Count votes per option
    vote_counts = (
        db.query(PollVote.option_id, func.count(PollVote.id))
        .filter(PollVote.poll_id == poll.id)
        .group_by(PollVote.option_id)
        .all()
    )
    count_map = {opt_id: count for opt_id, count in vote_counts}
    total_votes = sum(count_map.values())

    # Check if current user voted
    user_voted_option_id = None
    if current_user_id:
        user_vote = (
            db.query(PollVote.option_id)
            .filter(PollVote.poll_id == poll.id, PollVote.user_id == current_user_id)
            .first()
        )
        if user_vote:
            user_voted_option_id = user_vote[0]

    options_data = []
    for opt in poll.options:
        options_data.append({
            "id": opt.id,
            "poll_id": opt.poll_id,
            "option_text": opt.option_text,
            "display_order": opt.display_order,
            "vote_count": count_map.get(opt.id, 0),
        })

    creator_username = poll.creator.profile.username if poll.creator and poll.creator.profile else "Unknown"

    return {
        "id": poll.id,
        "room_id": poll.room_id,
        "creator_id": poll.creator_id,
        "creator_username": creator_username,
        "question": poll.question,
        "is_closed": poll.is_closed,
        "created_at": poll.created_at,
        "closed_at": poll.closed_at,
        "total_votes": total_votes,
        "options": options_data,
        "user_voted_option_id": user_voted_option_id,
    }


def create_poll(
    db: Session,
    room_id: int,
    creator: User,
    question: str,
    options: List[str]
) -> Dict[str, Any]:
    """Creates a new poll in a room with validation."""
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Room not found.")

    if check_and_update_room_expiry(room, db) or room.status != RoomStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot create poll in an expired or closed room.")

    # Check read-only restriction
    if is_user_subject_to_read_only(db, creator.id, room_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are currently under a read-only restriction and cannot create polls."
        )

    # Validate options
    cleaned_options = [opt.strip() for opt in options if opt and opt.strip()]
    if len(cleaned_options) < 2:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Poll must have at least two distinct options.")
    if len(cleaned_options) > 10:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Poll cannot have more than 10 options.")

    # Check distinctness
    seen = set()
    unique_options = []
    for opt in cleaned_options:
        lowered = opt.lower()
        if lowered not in seen:
            seen.add(lowered)
            unique_options.append(opt)

    if len(unique_options) < 2:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Poll options must be distinct.")

    poll = Poll(
        room_id=room_id,
        creator_id=creator.id,
        question=question.strip(),
        is_closed=False,
        created_at=datetime.now(timezone.utc)
    )
    db.add(poll)
    db.flush()

    for idx, opt_text in enumerate(unique_options):
        opt = PollOption(
            poll_id=poll.id,
            option_text=opt_text,
            display_order=idx
        )
        db.add(opt)

    db.commit()
    db.refresh(poll)

    return format_poll_response(poll, db, current_user_id=creator.id)


def get_room_polls(db: Session, room_id: int, current_user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Retrieves all polls for a room ordered by creation date descending."""
    polls = (
        db.query(Poll)
        .filter(Poll.room_id == room_id)
        .order_by(Poll.created_at.desc(), Poll.id.desc())
        .all()
    )
    return [format_poll_response(p, db, current_user_id) for p in polls]


def get_poll_by_id(db: Session, poll_id: int, current_user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Retrieves single poll by ID."""
    poll = db.query(Poll).filter(Poll.id == poll_id).first()
    if not poll:
        return None
    return format_poll_response(poll, db, current_user_id)


def vote_poll(db: Session, poll_id: int, user: User, option_id: int) -> Dict[str, Any]:
    """Records a user vote for a poll option."""
    poll = db.query(Poll).filter(Poll.id == poll_id).first()
    if not poll:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poll not found.")

    if poll.is_closed:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Poll is closed.")

    room = db.query(Room).filter(Room.id == poll.room_id).first()
    if not room or check_and_update_room_expiry(room, db) or room.status != RoomStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Room is closed or expired.")

    # Check read-only restriction
    if is_user_subject_to_read_only(db, user.id, poll.room_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are currently under a read-only restriction and cannot vote in polls."
        )

    # Check if option exists in this poll
    option = db.query(PollOption).filter(PollOption.id == option_id, PollOption.poll_id == poll_id).first()
    if not option:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Selected option does not belong to this poll.")

    # Check if user already voted in this poll
    existing_vote = db.query(PollVote).filter(PollVote.poll_id == poll_id, PollVote.user_id == user.id).first()
    if existing_vote:
        if existing_vote.option_id == option_id:
            # Idempotent: user tapped the option they already selected
            return format_poll_response(poll, db, current_user_id=user.id)
        # Update vote to the new option
        existing_vote.option_id = option_id
        existing_vote.voted_at = datetime.now(timezone.utc)
        db.commit()
        return format_poll_response(poll, db, current_user_id=user.id)

    vote = PollVote(
        poll_id=poll_id,
        option_id=option_id,
        user_id=user.id,
        voted_at=datetime.now(timezone.utc)
    )
    db.add(vote)
    db.commit()

    return format_poll_response(poll, db, current_user_id=user.id)


def close_poll(db: Session, poll_id: int, user: User) -> Dict[str, Any]:
    """Closes an active poll. Only creator, room creator, or admin may close."""
    poll = db.query(Poll).filter(Poll.id == poll_id).first()
    if not poll:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Poll not found.")

    room = db.query(Room).filter(Room.id == poll.room_id).first()
    is_room_creator = room and room.creator_id == user.id
    is_poll_creator = poll.creator_id == user.id

    if not (is_poll_creator or is_room_creator or user.is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the poll creator, room creator, or an administrator can close this poll."
        )

    if not poll.is_closed:
        poll.is_closed = True
        poll.closed_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(poll)

    return format_poll_response(poll, db, current_user_id=user.id)
