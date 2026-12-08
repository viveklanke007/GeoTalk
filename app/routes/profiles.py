import os
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import get_current_user, verify_csrf_token
from app.models.user import User, Profile
from app.schemas.auth import UserPublicProfile, ProfileUpdateRequest
from app.services.media_service import (
    get_file_extension,
    process_avatar,
    save_avatar_file,
    delete_avatar_file_safely
)

router = APIRouter(prefix="/api/profiles", tags=["Profiles"])
settings = get_settings()


@router.get(
    "/me",
    response_model=UserPublicProfile,
    summary="Get authenticated user's public profile"
)
def get_my_profile(
    current_user: User = Depends(get_current_user)
):
    """Returns the authenticated user's permanent public profile."""
    if not current_user.profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Profile not found."
        )
    return current_user.profile


@router.patch(
    "/me",
    response_model=UserPublicProfile,
    dependencies=[Depends(verify_csrf_token)],
    summary="Update authenticated user's permanent profile"
)
def update_my_profile(
    payload: ProfileUpdateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Updates the authenticated user's permanent public profile (username, avatar, bio).
    Never creates a new profile; maintains the user's single permanent identity.
    """
    profile = current_user.profile
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Profile not found."
        )

    # 1. Update username if provided
    if payload.username is not None:
        new_username = payload.username.strip()
        if new_username != profile.username:
            conflict = db.query(Profile).filter(
                Profile.username == new_username,
                Profile.user_id != current_user.id
            ).first()
            if conflict:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This username is already taken. Please choose another."
                )
            profile.username = new_username

    # 2. Update avatar if provided
    if payload.avatar is not None:
        if payload.avatar in settings.allowed_avatars_list:
            # Reverting or selecting preset - clean up old custom avatar if present
            if profile.avatar and profile.avatar.startswith("custom_avatar_"):
                delete_avatar_file_safely(profile.avatar)
            profile.avatar = payload.avatar
        elif payload.avatar.startswith("custom_avatar_") and f"_{current_user.id}_" in payload.avatar:
            profile.avatar = payload.avatar
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Invalid avatar selection. Allowed presets: {', '.join(settings.allowed_avatars_list)}"
            )

    # 3. Update bio if provided
    if payload.bio is not None:
        profile.bio = payload.bio.strip() if payload.bio.strip() else None

    db.commit()
    db.refresh(profile)
    return profile


@router.post(
    "/me/avatar",
    response_model=UserPublicProfile,
    dependencies=[Depends(verify_csrf_token)],
    summary="Upload custom profile avatar (JPEG, PNG, WebP)"
)
async def upload_custom_avatar(
    avatar: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db)
):
    """
    Validates, crops, standardizes, and stores user-uploaded custom avatar.
    Automatically replaces and safely cleans up previously uploaded custom avatar.
    """
    profile = current_user.profile
    if not profile:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Profile not found.")

    if not avatar or not avatar.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No avatar image provided.")

    ext = get_file_extension(avatar.filename)
    if ext not in ("jpg", "jpeg", "png", "webp"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported image format. Allowed formats: JPEG, PNG, WebP."
        )

    data = await avatar.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty.")

    try:
        processed_webp = process_avatar(data)
    except ValueError as ve:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(ve))

    # Clean up previous custom avatar file if present
    if profile.avatar and profile.avatar.startswith("custom_avatar_"):
        delete_avatar_file_safely(profile.avatar)

    # Save new avatar
    new_avatar_filename = save_avatar_file(current_user.id, processed_webp)
    profile.avatar = new_avatar_filename

    db.commit()
    db.refresh(profile)
    return profile


@router.get(
    "/avatars/{filename}",
    summary="Serve custom user avatar image"
)
def get_custom_avatar(filename: str):
    """Safely serves custom avatar images with path traversal protection."""
    # Prevent path traversal
    safe_name = os.path.basename(filename)
    if safe_name != filename or not filename.startswith("custom_avatar_"):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid avatar filename.")

    path = os.path.abspath(os.path.join(settings.AVATAR_UPLOAD_DIR, safe_name))
    if not os.path.exists(path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Avatar not found.")

    headers = {
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "public, max-age=86400"
    }

    return FileResponse(
        path=path,
        media_type="image/webp",
        headers=headers
    )


@router.get(
    "/{username}",
    response_model=UserPublicProfile,
    summary="Get any user's public profile by username"
)
def get_user_profile(
    username: str,
    db: Session = Depends(get_db)
):
    """
    Returns public profile for any user by their permanent username.
    Strictly leaks zero private account identifiers, email addresses, or session data.
    """
    profile = db.query(Profile).filter(Profile.username == username.strip()).first()
    if not profile:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User profile not found."
        )
    return profile
