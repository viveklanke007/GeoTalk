from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import (
    get_current_user,
    get_current_session,
    verify_csrf_token,
    get_session_token_from_request
)
from app.models.user import User, SessionModel
from app.schemas.auth import (
    RegisterRequest,
    LoginRequest,
    UserPrivateResponse,
    MessageResponse
)
from app.services.auth_service import (
    register_user,
    authenticate_user,
    create_session,
    revoke_session
)

router = APIRouter(prefix="/api/auth", tags=["Authentication"])
settings = get_settings()


def set_auth_cookies(response: Response, raw_session_token: str, csrf_token: str) -> None:
    """Sets secure HttpOnly session cookie and readable CSRF cookie on response."""
    max_age_seconds = settings.SESSION_EXPIRE_DAYS * 24 * 3600

    # HttpOnly session cookie
    response.set_cookie(
        key=settings.SESSION_COOKIE_NAME,
        value=raw_session_token,
        max_age=max_age_seconds,
        httponly=True,
        samesite=settings.SESSION_COOKIE_SAMESITE,
        secure=settings.is_cookie_secure,
        path="/"
    )

    # Readable CSRF cookie for client-side JavaScript headers
    response.set_cookie(
        key=settings.CSRF_COOKIE_NAME,
        value=csrf_token,
        max_age=max_age_seconds,
        httponly=False,
        samesite=settings.SESSION_COOKIE_SAMESITE,
        secure=settings.is_cookie_secure,
        path="/"
    )


def clear_auth_cookies(response: Response) -> None:
    """Clears session and CSRF cookies on logout."""
    response.delete_cookie(key=settings.SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=settings.CSRF_COOKIE_NAME, path="/")


@router.post(
    "/register",
    response_model=UserPrivateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user"
)
def register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db)
):
    """Registers a user and establishes their session."""
    user = register_user(
        db=db,
        email=payload.email,
        password=payload.password,
        username=payload.username,
        bio=payload.bio,
        avatar=payload.avatar
    )

    # Create active session immediately upon registration
    client_ip = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    raw_token, csrf_token, _ = create_session(
        db=db,
        user_id=user.id,
        ip_address=client_ip,
        user_agent=user_agent
    )

    set_auth_cookies(response, raw_token, csrf_token)
    return user


class LoginRateLimiter:
    def __init__(self, max_attempts: int = 10, window_seconds: int = 300):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.attempts = {}

    def is_rate_limited(self, key: str) -> bool:
        import time
        now = time.time()
        self.attempts[key] = [t for t in self.attempts.get(key, []) if now - t < self.window_seconds]
        return len(self.attempts[key]) >= self.max_attempts

    def record_attempt(self, key: str) -> None:
        import time
        if key not in self.attempts:
            self.attempts[key] = []
        self.attempts[key].append(time.time())

    def clear(self, key: str) -> None:
        self.attempts.pop(key, None)


login_limiter = LoginRateLimiter(max_attempts=10, window_seconds=300)


@router.post(
    "/login",
    response_model=UserPrivateResponse,
    summary="Log in an existing user"
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db)
):
    """Authenticates credentials, rotates session to prevent fixation, enforces rate limiting, and returns profile."""
    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"{client_ip}:{payload.email.lower().strip()}"

    if login_limiter.is_rate_limited(rate_key):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed login attempts. Please wait a few minutes before trying again."
        )

    # Session rotation: invalidate any existing session passed by the client
    existing_token = get_session_token_from_request(request)
    if existing_token:
        revoke_session(db, existing_token)

    user = authenticate_user(db=db, email=payload.email, password=payload.password)
    if not user:
        login_limiter.record_attempt(rate_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password."
        )

    # Successful login resets failed attempts for this key
    login_limiter.clear(rate_key)

    if not user.is_active:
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

    # Create new session
    client_ip = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    raw_token, csrf_token, _ = create_session(
        db=db,
        user_id=user.id,
        ip_address=client_ip,
        user_agent=user_agent
    )

    set_auth_cookies(response, raw_token, csrf_token)
    return user


@router.post(
    "/logout",
    response_model=MessageResponse,
    dependencies=[Depends(verify_csrf_token)],
    summary="Log out and revoke session"
)
def logout(
    response: Response,
    session_record: SessionModel = Depends(get_current_session),
    db: Session = Depends(get_db)
):
    """Revokes the current session and clears authentication cookies."""
    session_record.is_revoked = True
    db.commit()
    clear_auth_cookies(response)
    return {"success": True, "message": "Successfully logged out."}


@router.get(
    "/me",
    response_model=UserPrivateResponse,
    summary="Get authenticated user details"
)
def get_me(
    current_user: User = Depends(get_current_user)
):
    """Returns the authenticated user's private account and public profile data."""
    return current_user


@router.get(
    "/csrf",
    summary="Retrieve CSRF token for authenticated session"
)
def get_csrf(
    session_record: SessionModel = Depends(get_current_session)
):
    """Returns the CSRF token for the currently active session."""
    return {"csrf_token": session_record.csrf_token}
