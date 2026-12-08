from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.database import check_db_connection
from app.routes.auth import router as auth_router
from app.routes.profiles import router as profiles_router
from app.routes.rooms import router as rooms_router
from app.routes.messages import router as messages_router, messages_router as messages_direct_router
from app.routes.polls import router as polls_router
from app.routes.moderation import router as moderation_router
from app.routes.media import router as media_router
from app.websocket.chat import router as ws_router

from app.workers.expiry_worker import expiry_worker
from app.services.media_service import ensure_upload_dirs

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Ensure local upload directories exist outside static
    ensure_upload_dirs()

    # Ensure database models and relationships are initialized for MongoDB
    import app.models  # noqa: F401
    from app.database import Base, init_db
    init_db()

    # Startup validation: verify database connection
    db_check = check_db_connection()
    if not db_check.get("alive"):
        print(f"[GeoTalk WARNING] Initial MongoDB connection check failed: {db_check.get('error')}")
    else:
        print(f"[GeoTalk INFO] Connected to MongoDB Server version {db_check.get('version')}")

    # Start background expiry worker
    if settings.EXPIRY_WORKER_ENABLED:
        expiry_worker.start()

    yield

    # Clean shutdown of background worker
    if settings.EXPIRY_WORKER_ENABLED:
        await expiry_worker.stop()


app = FastAPI(
    title="GeoTalk API",
    description="Location-based temporary discussion platform for campus, events, and workshops",
    version="0.1.0",
    lifespan=lifespan
)

# Narrow CORS configuration
allowed_origins = [
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]
if settings.APP_ENV == "development":
    allowed_origins.extend(["http://127.0.0.1:3000", "http://localhost:3000"])

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "geolocation=(self)"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com data:; "
        "img-src 'self' data: blob:; "
        "media-src 'self' data: blob:; "
        "connect-src 'self' ws: wss:; "
        "frame-ancestors 'none';"
    )
    if request.url.scheme == "https" or settings.SESSION_COOKIE_SECURE:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response

# Static files & templates
app.mount("/static", StaticFiles(directory="app/static"), name="static")
templates = Jinja2Templates(directory="app/templates")

# Register API routers
app.include_router(auth_router)
app.include_router(profiles_router)
app.include_router(rooms_router)
app.include_router(messages_router)
app.include_router(messages_direct_router)
app.include_router(media_router)
app.include_router(polls_router)
app.include_router(moderation_router)
app.include_router(ws_router)


# UI View Routes
@app.get("/")
def root(request: Request):
    accept = request.headers.get("accept", "")
    if "text/html" in accept and "application/json" not in accept:
        return templates.TemplateResponse(request=request, name="index.html")
    return JSONResponse({
        "app": "GeoTalk",
        "status": "online",
        "environment": settings.APP_ENV,
        "message": "Welcome to GeoTalk - Location-based temporary discussions"
    })


@app.get("/register")
def register_page(request: Request):
    return templates.TemplateResponse(request=request, name="register.html")


@app.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request=request, name="login.html")


@app.get("/profile")
def profile_page(request: Request):
    return templates.TemplateResponse(request=request, name="profile.html")


@app.get("/profile/edit")
def edit_profile_page(request: Request):
    return templates.TemplateResponse(request=request, name="edit_profile.html")


@app.get("/profile/{username}")
def public_profile_page(request: Request, username: str):
    return templates.TemplateResponse(request=request, name="profile.html")


@app.get("/rooms")
def nearby_rooms_page(request: Request):
    return templates.TemplateResponse(request=request, name="nearby_rooms.html")


@app.get("/rooms/create")
def create_room_page(request: Request):
    return templates.TemplateResponse(request=request, name="create_room.html")


@app.get("/rooms/{room_id}")
def room_details_page(request: Request, room_id: int):
    return templates.TemplateResponse(request=request, name="room_details.html", context={"room_id": room_id})


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=status.HTTP_204_NO_CONTENT)



# Health check routes
@app.get("/api/health")
def health_check():
    return {
        "status": "healthy",
        "app": "ZoneTalk",
        "environment": settings.APP_ENV
    }


@app.get("/api/health/db")
def health_check_db():
    check = check_db_connection()
    if not check.get("alive"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "unhealthy", "database": check}
        )
    return {
        "status": "healthy",
        "database": check
    }
