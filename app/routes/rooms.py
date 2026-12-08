from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, get_current_user_optional, verify_csrf_token
from app.models.user import User
from app.models.room import Room, RoomMember
from app.schemas.auth import MessageResponse
from app.schemas.rooms import (
    RoomCreateRequest,
    RoomResponse,
    LocationVerifyRequest,
    LocationVerifyResponse,
    RoomJoinRequest,
    RoomJoinResponse,
    RoomRecheckRequest,
    RoomRecheckResponse
)
from app.services.geofencing import (
    validate_coordinates,
    is_location_accuracy_acceptable
)
from app.services.room_service import (
    create_room,
    get_room_or_404,
    get_room_metadata_dict,
    discover_nearby_eligible_rooms,
    join_room,
    leave_room,
    close_room,
    recheck_member_location
)

router = APIRouter(tags=["Rooms & Geofencing"])


@router.post(
    "/api/location/verify",
    response_model=LocationVerifyResponse,
    summary="Verify client coordinates and GPS accuracy"
)
def verify_location(payload: LocationVerifyRequest):
    """Validates user submitted geographic coordinates and reported GPS accuracy."""
    try:
        lat, lon = validate_coordinates(payload.latitude, payload.longitude)
        settings = get_settings()
        is_reliable = is_location_accuracy_acceptable(payload.accuracy, max_allowed_meters=settings.MAX_GPS_ACCURACY_METERS)
        msg = "Coordinates verified." if is_reliable else f"GPS accuracy reading is too coarse (limit: {settings.MAX_GPS_ACCURACY_METERS:.0f}m)."

        return {
            "valid": True,
            "latitude": lat,
            "longitude": lon,
            "accuracy": payload.accuracy,
            "is_accuracy_reliable": is_reliable,
            "message": msg
        }
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(e)
        )


@router.post(
    "/api/rooms",
    response_model=RoomResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(verify_csrf_token)],
    summary="Create a new geofenced discussion room"
)
def api_create_room(
    payload: RoomCreateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Creates a new room with configured radius and duration, setting creator as active member."""
    room = create_room(db, current_user, payload)
    return get_room_metadata_dict(room, payload.center_latitude, payload.center_longitude, current_user=current_user)


@router.get(
    "/api/rooms/nearby",
    response_model=List[RoomResponse],
    summary="Discover active rooms user is eligible to join based on location"
)
def get_nearby_rooms(
    lat: float = Query(..., ge=-90.0, le=90.0, description="User latitude"),
    lng: float = Query(..., ge=-180.0, le=180.0, description="User longitude"),
    accuracy: Optional[float] = Query(None, ge=0.0, description="GPS accuracy in meters"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Returns only ACTIVE, unexpired rooms where the authenticated user is currently inside the radius.
    Enforced strictly server-side using Haversine formula.
    """
    return discover_nearby_eligible_rooms(db, lat, lng, accuracy)


@router.get(
    "/api/rooms/{room_id}",
    response_model=RoomResponse,
    summary="Get room details and approximate distance"
)
def get_room_details(
    room_id: int,
    lat: Optional[float] = Query(None, ge=-90.0, le=90.0),
    lng: Optional[float] = Query(None, ge=-180.0, le=180.0),
    current_user: Optional[User] = Depends(get_current_user_optional),
    db: Session = Depends(get_db)
):
    """Fetches room information, calculates remaining duration, and optional distance."""
    room = get_room_or_404(db, room_id)
    return get_room_metadata_dict(room, lat, lng, current_user=current_user)


@router.post(
    "/api/rooms/{room_id}/join",
    response_model=RoomJoinResponse,
    dependencies=[Depends(verify_csrf_token)],
    summary="Join a room with server-side geofence verification"
)
def api_join_room(
    room_id: int,
    payload: RoomJoinRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Authorizes and records room membership if user coordinates fall inside permitted radius."""
    room = get_room_or_404(db, room_id)
    member, dist = join_room(db, current_user, room, payload.latitude, payload.longitude, payload.accuracy)
    return {
        "success": True,
        "room_id": room.id,
        "room_name": room.name,
        "distance_meters": dist,
        "radius_meters": room.radius_meters,
        "is_in_zone": member.is_in_zone,
        "message": f"Successfully joined {room.name}."
    }


@router.post(
    "/api/rooms/{room_id}/leave",
    response_model=MessageResponse,
    dependencies=[Depends(verify_csrf_token)],
    summary="Leave a discussion room"
)
def api_leave_room(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Deactivates user's membership in the room."""
    room = get_room_or_404(db, room_id)
    left = leave_room(db, current_user, room)
    msg = "Left the room successfully." if left else "You were not an active member of this room."
    return {"success": True, "message": msg}


@router.post(
    "/api/rooms/{room_id}/close",
    response_model=RoomResponse,
    dependencies=[Depends(verify_csrf_token)],
    summary="Close an active room (Creator or Administrator only)"
)
async def api_close_room(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Manually closes room, deactivating participants and preventing new joins."""
    from app.websocket.chat import manager
    room = get_room_or_404(db, room_id)
    closed = close_room(db, current_user, room)
    await manager.notify_and_close_room(room_id, "Room closed by creator.")
    return get_room_metadata_dict(closed)


@router.post(
    "/api/rooms/{room_id}/recheck",
    response_model=RoomRecheckResponse,
    dependencies=[Depends(verify_csrf_token)],
    summary="Periodic location check and grace period enforcement"
)
def api_recheck_location(
    room_id: int,
    payload: RoomRecheckRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Rechecks participant coordinates during active discussion.
    Triggers grace period countdown if outside radius; deactivates after grace period expires.
    """
    room = get_room_or_404(db, room_id)
    return recheck_member_location(
        db, current_user, room,
        payload.latitude, payload.longitude, payload.accuracy
    )


@router.get(
    "/api/rooms/{room_id}/participants",
    summary="Get active participants for a room"
)
def get_room_participants(
    room_id: int,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """Returns active room participants with usernames, avatars, and zone status."""
    room = get_room_or_404(db, room_id)

    # Active membership or creator check
    member = db.query(RoomMember).filter_by(room_id=room_id, user_id=current_user.id, is_active=True).first()
    if not member and room.creator_id != current_user.id and not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active room membership required to view participants."
        )

    active_members = db.query(RoomMember).filter_by(room_id=room_id, is_active=True).all()
    from app.websocket.chat import is_user_subject_to_read_only
    participants = []
    for m in active_members:
        u = m.user
        prof = u.profile if u else None
        participants.append({
            "user_id": m.user_id,
            "username": prof.username if prof else "Participant",
            "avatar": prof.avatar if prof else "preset_1.png",
            "bio": prof.bio if prof else "",
            "is_host": (m.user_id == room.creator_id),
            "is_self": (m.user_id == current_user.id),
            "is_in_zone": m.is_in_zone,
            "is_restricted": is_user_subject_to_read_only(db, m.user_id, room_id),
            "distance_meters": round(m.distance_meters, 1) if m.distance_meters is not None else None,
            "joined_at": m.joined_at.isoformat() if m.joined_at else None
        })

    return {
        "room_id": room_id,
        "count": len(participants),
        "participants": participants
    }

