import secrets
from typing import Optional
from fastapi import Request, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.user import User, SessionModel
from app.services.auth_service import get_active_session

settings = get_settings()


def get_session_token_from_request(request: Request) -> Optional[str]:
    """Extracts raw session token from cookies or authorization headers."""
    # 1. Primary: HttpOnly session cookie
    token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    if token:
        return token

    # 2. Fallback for testing / direct API clients: Authorization: Bearer <token>
    auth_header = request.headers.get("Authorization")
    if auth_header and auth_header.startswith("Bearer "):
        return auth_header[7:].strip()

    # 3. Fallback: X-Session-Token header
    return request.headers.get("X-Session-Token")


def get_current_session(
    request: Request,
    db: Session = Depends(get_db)
) -> SessionModel:
    """Dependency that resolves and validates the active session."""
    token = get_session_token_from_request(request)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in."
        )

    session_record = get_active_session(db, token)
    if not session_record:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid. Please log in again."
        )

    return session_record


def get_current_user(
    session_record: SessionModel = Depends(get_current_session)
) -> User:
    """Dependency that returns the authenticated User for an active session."""
    user = session_record.user
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is inactive."
        )

    if user.is_suspended:
        reason = user.suspension_reason or "Account suspended for community policy violations."
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Account is suspended: {reason}"
        )

    return user


def get_current_user_optional(
    request: Request,
    db: Session = Depends(get_db)
) -> Optional[User]:
    """Dependency that returns the authenticated User if valid session exists, or None."""
    token = get_session_token_from_request(request)
    if not token:
        return None
    session_record = get_active_session(db, token)
    if not session_record or not session_record.user or not session_record.user.is_active or session_record.user.is_suspended:
        return None
    return session_record.user


def verify_csrf_token(
    request: Request,
    session_record: SessionModel = Depends(get_current_session)
) -> None:
    """
    Validates CSRF token for state-changing requests.
    Expects X-CSRF-Token header matching the active session's csrf_token.
    """
    if request.method in ("POST", "PATCH", "PUT", "DELETE"):
        csrf_header = request.headers.get("X-CSRF-Token")
        if not csrf_header or not secrets.compare_digest(csrf_header, session_record.csrf_token):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="CSRF token validation failed."
            )
