import hashlib
import secrets
from datetime import datetime, timezone, timedelta
from typing import Optional, Tuple
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHash
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from fastapi import HTTPException, status

from app.config import get_settings
from app.models.user import User, Profile, SessionModel

settings = get_settings()
_ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4, hash_len=32)


def hash_password(password: str) -> str:
    """Hashes a plaintext password using Argon2id."""
    return _ph.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    """Verifies a plaintext password against an Argon2id hash."""
    try:
        return _ph.verify(hashed_password, password)
    except (VerifyMismatchError, VerificationError, InvalidHash):
        return False


def hash_token(raw_token: str) -> str:
    """Computes SHA-256 hex digest of a session token for secure database storage."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def register_user(
    db: Session,
    email: str,
    password: str,
    username: str,
    bio: Optional[str] = None,
    avatar: Optional[str] = None
) -> User:
    """
    Registers a new user and creates their single permanent public profile.
    Enforces uniqueness of email and username.
    """
    email_clean = email.strip().lower()
    username_clean = username.strip()

    # Pre-check email uniqueness
    existing_email = db.query(User).filter(User.email == email_clean).first()
    if existing_email:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email address already exists."
        )

    # Pre-check username uniqueness
    existing_username = db.query(Profile).filter(Profile.username == username_clean).first()
    if existing_username:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This username is already taken. Please choose another."
        )

    # Validate avatar against allowed preset list
    selected_avatar = avatar or "preset_1.png"
    if selected_avatar not in settings.allowed_avatars_list:
        selected_avatar = "preset_1.png"

    pwd_hash = hash_password(password)

    user = User(
        email=email_clean,
        password_hash=pwd_hash,
        is_active=True,
        is_suspended=False
    )
    profile = Profile(
        user=user,
        username=username_clean,
        avatar=selected_avatar,
        bio=bio.strip() if bio else None
    )

    try:
        db.add(user)
        db.add(profile)
        db.commit()
        db.refresh(user)
        db.refresh(profile)
        return user
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email or username already exists."
        )


def authenticate_user(db: Session, email: str, password: str) -> Optional[User]:
    """Validates user credentials and returns the User model if authenticated."""
    email_clean = email.strip().lower()
    user = db.query(User).filter(User.email == email_clean).first()
    if not user:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def create_session(
    db: Session,
    user_id: int,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None
) -> Tuple[str, str, SessionModel]:
    """
    Creates a new authenticated session with an unpredictable token and CSRF secret.
    Stores the SHA-256 hash in the database, returning the raw token for HttpOnly cookie setting.
    """
    raw_session_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    token_digest = hash_token(raw_session_token)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=settings.SESSION_EXPIRE_DAYS)

    session_record = SessionModel(
        session_token=token_digest,
        user_id=user_id,
        csrf_token=csrf_token,
        ip_address=ip_address[:45] if ip_address else None,
        user_agent=user_agent[:255] if user_agent else None,
        is_revoked=False,
        expires_at=expires_at,
        created_at=now,
        last_activity_at=now
    )

    db.add(session_record)
    db.commit()
    db.refresh(session_record)
    return raw_session_token, csrf_token, session_record


def get_active_session(db: Session, raw_session_token: str) -> Optional[SessionModel]:
    """Retrieves an active, unexpired, non-revoked session by raw session token."""
    if not raw_session_token:
        return None

    token_digest = hash_token(raw_session_token)
    now = datetime.now(timezone.utc)

    session_record = db.query(SessionModel).filter(
        SessionModel.session_token == token_digest,
        SessionModel.is_revoked == False,
        SessionModel.expires_at > now
    ).first()

    if session_record:
        # Update last activity
        session_record.last_activity_at = now
        db.commit()

    return session_record


def revoke_session(db: Session, raw_session_token: str) -> bool:
    """Revokes an active session."""
    if not raw_session_token:
        return False

    token_digest = hash_token(raw_session_token)
    session_record = db.query(SessionModel).filter(
        SessionModel.session_token == token_digest
    ).first()

    if session_record:
        session_record.is_revoked = True
        db.commit()
        return True
    return False


def revoke_all_user_sessions(db: Session, user_id: int) -> int:
    """Revokes all active sessions for a user (e.g., after password change or suspension)."""
    count = db.query(SessionModel).filter(
        SessionModel.user_id == user_id,
        SessionModel.is_revoked == False
    ).update({"is_revoked": True})
    db.commit()
    return count
