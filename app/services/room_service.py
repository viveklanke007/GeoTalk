import secrets
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Optional, List, Tuple
from sqlalchemy.orm import Session
from fastapi import HTTPException, status

from app.config import get_settings
from app.models.room import Room, RoomMember, RoomStatus
from app.models.user import User
from app.schemas.rooms import RoomCreateRequest
from app.services.geofencing import (
    haversine_distance,
    is_location_accuracy_acceptable,
    validate_coordinates
)
from app.services.expiry_service import (
    check_and_update_room_expiry,
    expire_and_cleanup_room,
    expire_overdue_rooms,
    get_current_utc_time
)

settings = get_settings()


def create_room(db: Session, creator: User, payload: RoomCreateRequest) -> Room:
    """
    Creates a new geofenced discussion room.
    Validates coordinates, radius, and duration on server.
    """
    if creator.is_suspended:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Suspended accounts cannot create rooms."
        )

    # Validate coordinate bounds
    lat, lon = validate_coordinates(payload.center_latitude, payload.center_longitude)

    # Ensure radius and duration are strictly from configured allowed values
    if payload.radius_meters not in settings.allowed_radii:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Radius {payload.radius_meters}m is not permitted. Allowed: {settings.allowed_radii}"
        )

    if payload.duration_hours not in settings.allowed_durations:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Duration {payload.duration_hours}h is not permitted. Allowed: {settings.allowed_durations}"
        )

    # Calculate expiration timestamp using UTC
    now = get_current_utc_time()
    expires_at = now + timedelta(hours=payload.duration_hours)

    # Generate unique room code (e.g. 8-char uppercase hex)
    room_code = f"ZT-{secrets.token_hex(3).upper()}"

    room = Room(
        room_code=room_code,
        name=payload.name,
        description=payload.description,
        category=payload.category or "general",
        center_latitude=Decimal(str(lat)),
        center_longitude=Decimal(str(lon)),
        radius_meters=payload.radius_meters,
        duration_hours=payload.duration_hours,
        status=RoomStatus.ACTIVE,
        creator_id=creator.id,
        created_at=now,
        expires_at=expires_at
    )

    db.add(room)
    db.commit()
    db.refresh(room)

    # Automatically register creator as first active member
    creator_member = RoomMember(
        room_id=room.id,
        user_id=creator.id,
        joined_at=now,
        last_seen_at=now,
        last_latitude=Decimal(str(lat)),
        last_longitude=Decimal(str(lon)),
        distance_meters=0.0,
        is_in_zone=True,
        is_active=True
    )
    db.add(creator_member)
    db.commit()

    return room


def get_room_or_404(db: Session, room_id: int) -> Room:
    """Retrieves room and updates its status if overdue."""
    room = db.query(Room).filter(Room.id == room_id).first()
    if not room:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Room not found."
        )

    check_and_update_room_expiry(room, db)
    return room


def get_room_metadata_dict(
    room: Room,
    user_lat: Optional[float] = None,
    user_lon: Optional[float] = None,
    current_user: Optional[User] = None
) -> dict:
    """Builds presentation dictionary with distance, remaining time, and membership status."""
    now = get_current_utc_time()
    expires = room.expires_at
    if expires and expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)

    created = room.created_at
    if created and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)

    remaining_secs = max(0, int((expires - now).total_seconds()))

    dist: Optional[float] = None
    in_zone: Optional[bool] = None
    if user_lat is not None and user_lon is not None:
        dist = haversine_distance(
            user_lat, user_lon,
            float(room.center_latitude), float(room.center_longitude)
        )
        in_zone = (dist <= float(room.radius_meters))

    active_members = len([m for m in room.members if m.is_active])

    creator_name = "Unknown"
    creator_avatar = "preset_1.png"
    if room.creator and room.creator.profile:
        creator_name = room.creator.profile.username
        creator_avatar = room.creator.profile.avatar

    is_creator = False
    is_member = False
    if current_user:
        if current_user.id == room.creator_id:
            is_creator = True
            is_member = True
        else:
            is_member = any(m.user_id == current_user.id and m.is_active for m in room.members)

    return {
        "id": room.id,
        "room_code": room.room_code,
        "name": room.name,
        "description": room.description,
        "category": room.category,
        "center_latitude": float(room.center_latitude),
        "center_longitude": float(room.center_longitude),
        "radius_meters": room.radius_meters,
        "duration_hours": room.duration_hours,
        "status": room.status.value if hasattr(room.status, "value") else str(room.status),
        "expires_at": expires,
        "created_at": created,
        "creator_id": room.creator_id,
        "creator_username": creator_name,
        "creator_avatar": creator_avatar,
        "member_count": active_members,
        "distance_meters": dist,
        "is_in_zone": in_zone,
        "remaining_seconds": remaining_secs,
        "is_creator": is_creator,
        "is_member": is_member
    }


def discover_nearby_eligible_rooms(
    db: Session,
    user_lat: float,
    user_lon: float,
    accuracy: Optional[float] = None
) -> List[dict]:
    """
    Returns only ACTIVE, unexpired rooms where the user is currently eligible
    (distance <= room.radius_meters). Sorts by distance ascending.
    """
    validate_coordinates(user_lat, user_lon)
    expire_overdue_rooms(db)

    active_rooms = db.query(Room).filter(Room.status == RoomStatus.ACTIVE).all()
    eligible_list = []

    for room in active_rooms:
        if check_and_update_room_expiry(room, db):
            continue

        dist = haversine_distance(
            user_lat, user_lon,
            float(room.center_latitude), float(room.center_longitude)
        )

        # Access rule: distance <= radius_meters (exact boundary is eligible)
        if dist <= float(room.radius_meters):
            room_data = get_room_metadata_dict(room, user_lat, user_lon)
            eligible_list.append(room_data)

    # Sort nearest first
    eligible_list.sort(key=lambda x: x["distance_meters"] if x["distance_meters"] is not None else 999999)
    return eligible_list


def join_room(
    db: Session,
    user: User,
    room: Room,
    user_lat: float,
    user_lon: float,
    accuracy: Optional[float] = None
) -> Tuple[RoomMember, float]:
    """
    Enforces server-side geofencing and room status checks before creating/reactivating membership.
    """
    if user.is_suspended:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Suspended accounts cannot join discussion rooms."
        )

    # Re-verify room status and expiry
    if check_and_update_room_expiry(room, db) or room.status != RoomStatus.ACTIVE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Room is no longer active or has expired."
        )

    # Validate location accuracy
    current_settings = get_settings()
    if user.id != room.creator_id and not is_location_accuracy_acceptable(accuracy, max_allowed_meters=current_settings.MAX_GPS_ACCURACY_METERS):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Reported GPS accuracy is too coarse ({accuracy:.0f}m). Allowed limit is {current_settings.MAX_GPS_ACCURACY_METERS:.0f}m. "
                "Laptops without GPS hardware report coarse Wi-Fi/IP location. "
                "For laptop testing, use Chrome DevTools Sensors (F12 -> Sensors) or increase MAX_GPS_ACCURACY_METERS in .env."
            )
        )

    # Validate coordinate values
    lat, lon = validate_coordinates(user_lat, user_lon)

    # Calculate authoritative Haversine distance
    dist = haversine_distance(
        lat, lon,
        float(room.center_latitude), float(room.center_longitude)
    )

    # Geofencing access decision: distance <= radius_meters
    # Creator of the room is guaranteed access even if slight Wi-Fi GPS jitter occurs
    if user.id != room.creator_id and dist > float(room.radius_meters):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"You are outside the permitted zone ({dist:.1f}m away). Required radius is {room.radius_meters}m."
        )

    now = get_current_utc_time()
    existing_member = db.query(RoomMember).filter_by(room_id=room.id, user_id=user.id).first()

    if existing_member:
        existing_member.is_active = True
        existing_member.is_in_zone = True
        existing_member.outside_since = None
        existing_member.left_at = None
        existing_member.last_seen_at = now
        existing_member.last_latitude = Decimal(str(lat))
        existing_member.last_longitude = Decimal(str(lon))
        existing_member.distance_meters = dist
        db.commit()
        db.refresh(existing_member)
        return existing_member, dist
    else:
        new_member = RoomMember(
            room_id=room.id,
            user_id=user.id,
            joined_at=now,
            last_seen_at=now,
            last_latitude=Decimal(str(lat)),
            last_longitude=Decimal(str(lon)),
            distance_meters=dist,
            is_in_zone=True,
            is_active=True
        )
        db.add(new_member)
        db.commit()
        db.refresh(new_member)
        return new_member, dist


def leave_room(db: Session, user: User, room: Room) -> bool:
    """Marks user's room membership as inactive."""
    member = db.query(RoomMember).filter_by(room_id=room.id, user_id=user.id, is_active=True).first()
    if member:
        member.is_active = False
        member.left_at = get_current_utc_time()
        db.commit()
        return True
    return False


def close_room(db: Session, user: User, room: Room) -> Room:
    """Allows creator or admin to manually close an active room and clean up temporary content."""
    if room.creator_id != user.id and not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the room creator or an administrator can close this room."
        )

    expire_and_cleanup_room(db, room, target_status=RoomStatus.CLOSED)
    db.refresh(room)
    return room


def recheck_member_location(
    db: Session,
    user: User,
    room: Room,
    user_lat: float,
    user_lon: float,
    accuracy: Optional[float] = None
) -> dict:
    """
    Performs periodic location rechecks during room participation.
    Handles outside-zone warnings and grace period transitions.
    """
    member = db.query(RoomMember).filter_by(room_id=room.id, user_id=user.id, is_active=True).first()
    if not member:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You are not an active member of this room."
        )

    # Check if room expired
    if check_and_update_room_expiry(room, db) or room.status != RoomStatus.ACTIVE:
        member.is_active = False
        member.left_at = get_current_utc_time()
        db.commit()
        return {
            "status": "room_expired",
            "distance_meters": 0.0,
            "radius_meters": room.radius_meters,
            "is_in_zone": False,
            "message": "Room has expired or closed."
        }

    # Accuracy check
    current_settings = get_settings()
    if not is_location_accuracy_acceptable(accuracy, max_allowed_meters=current_settings.MAX_GPS_ACCURACY_METERS):
        return {
            "status": "inaccurate_reading",
            "distance_meters": member.distance_meters or 0.0,
            "radius_meters": room.radius_meters,
            "is_in_zone": member.is_in_zone,
            "message": f"Location reading has poor accuracy ({accuracy:.0f}m). Please wait for stable GPS."
        }


    lat, lon = validate_coordinates(user_lat, user_lon)
    dist = haversine_distance(
        lat, lon,
        float(room.center_latitude), float(room.center_longitude)
    )

    now = get_current_utc_time()
    member.last_seen_at = now
    member.last_latitude = Decimal(str(lat))
    member.last_longitude = Decimal(str(lon))
    member.distance_meters = dist

    # If within zone
    if dist <= float(room.radius_meters):
        member.is_in_zone = True
        member.outside_since = None
        db.commit()
        return {
            "status": "in_zone",
            "distance_meters": dist,
            "radius_meters": room.radius_meters,
            "is_in_zone": True,
            "message": "Inside room zone."
        }
    else:
        # User is outside zone
        if member.outside_since is None:
            # First time outside: start grace period
            member.outside_since = now
            member.is_in_zone = False
            db.commit()
            return {
                "status": "warning_grace_period",
                "distance_meters": dist,
                "radius_meters": room.radius_meters,
                "is_in_zone": False,
                "outside_seconds": 0.0,
                "remaining_grace_seconds": float(settings.OUTSIDE_ZONE_GRACE_SECONDS),
                "message": f"Outside zone ({dist:.1f}m). Grace period started."
            }
        else:
            outside_dt = member.outside_since
            if outside_dt.tzinfo is None:
                outside_dt = outside_dt.replace(tzinfo=timezone.utc)
            
            elapsed = (now - outside_dt).total_seconds()
            if elapsed >= settings.OUTSIDE_ZONE_GRACE_SECONDS:
                # Grace period expired
                member.is_in_zone = False
                member.is_active = False
                member.left_at = now
                db.commit()
                return {
                    "status": "grace_period_expired",
                    "distance_meters": dist,
                    "radius_meters": room.radius_meters,
                    "is_in_zone": False,
                    "outside_seconds": elapsed,
                    "remaining_grace_seconds": 0.0,
                    "message": "Outside zone grace period expired. Membership deactivated."
                }
            else:
                remaining = max(0.0, round(settings.OUTSIDE_ZONE_GRACE_SECONDS - elapsed, 1))
                db.commit()
                return {
                    "status": "warning_grace_period",
                    "distance_meters": dist,
                    "radius_meters": room.radius_meters,
                    "is_in_zone": False,
                    "outside_seconds": elapsed,
                    "remaining_grace_seconds": remaining,
                    "message": f"Outside zone ({dist:.1f}m). {remaining}s remaining in grace period."
                }
