from functools import lru_cache
from typing import List, Set
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    MONGODB_URL: str = "mongodb://127.0.0.1:27017"
    MONGODB_DB_NAME: str = "geotalk_db"
    DATABASE_URL: str = "mongodb://127.0.0.1:27017/geotalk_db"
    SECRET_KEY: str = "default_dev_secret_key_must_be_changed"
    APP_ENV: str = "development"

    # Session & Cookie settings
    SESSION_COOKIE_NAME: str = "zonetalk_session"
    CSRF_COOKIE_NAME: str = "zonetalk_csrf"
    SESSION_EXPIRE_DAYS: int = 7
    SESSION_COOKIE_SECURE: bool = False
    SESSION_COOKIE_SAMESITE: str = "lax"

    # Avatar configuration
    ALLOWED_AVATARS: str = "preset_1.png,preset_2.png,preset_3.png,preset_4.png,preset_5.png,preset_6.png"

    # Room and Geofencing configuration
    ROOM_DEFAULT_RADIUS_METERS: int = 600
    ROOM_DEFAULT_DURATION_HOURS: int = 6
    LOCATION_CHECK_INTERVAL_SECONDS: int = 30
    OUTSIDE_ZONE_GRACE_SECONDS: int = 60
    ROOM_ALLOWED_RADII_METERS: str = "100,300,600,1000,2000"
    ROOM_ALLOWED_DURATIONS_HOURS: str = "1,3,6,12,24"
    MAX_GPS_ACCURACY_METERS: float = 150000.0


    # Real-Time Chat configuration
    CHAT_MESSAGE_MAX_LENGTH: int = 1000
    CHAT_RATE_LIMIT_MESSAGES: int = 5
    CHAT_RATE_LIMIT_WINDOW_SECONDS: int = 3

    # Moderation configuration
    MODERATION_MIN_UNIQUE_REPORTERS: int = 3
    MODERATION_RESTRICTION_MINUTES: int = 15

    # Rich Media & Attachment configuration
    UPLOAD_DIR: str = "uploads"
    AVATAR_UPLOAD_DIR: str = "uploads/avatars"
    MEDIA_UPLOAD_DIR: str = "uploads/media"
    MAX_IMAGE_SIZE_BYTES: int = 10 * 1024 * 1024       # 10 MB
    MAX_VIDEO_SIZE_BYTES: int = 50 * 1024 * 1024       # 50 MB
    MAX_AUDIO_SIZE_BYTES: int = 20 * 1024 * 1024       # 20 MB
    MAX_VOICE_SIZE_BYTES: int = 20 * 1024 * 1024       # 20 MB
    MAX_DOCUMENT_SIZE_BYTES: int = 20 * 1024 * 1024    # 20 MB
    MAX_AVATAR_SIZE_BYTES: int = 5 * 1024 * 1024       # 5 MB
    MAX_ATTACHMENTS_PER_MESSAGE: int = 5
    ALLOWED_IMAGE_EXTENSIONS: str = "jpg,jpeg,png,webp,gif"
    ALLOWED_VIDEO_EXTENSIONS: str = "mp4,webm"
    ALLOWED_AUDIO_EXTENSIONS: str = "mp3,m4a,wav,ogg,webm,aac,flac,opus,weba"
    ALLOWED_DOCUMENT_EXTENSIONS: str = "pdf,txt,csv,docx,xlsx,pptx"
    ALLOWED_OTHER_DOCUMENT_EXTENSIONS: str = ""
    IMAGE_DECOMPRESSION_MAX_PIXELS: int = 10_000_000
    MAX_AVATAR_DIMENSION: int = 4096
    AVATAR_TARGET_SIZE: int = 256

    # Expiry Worker & Retention configuration
    EXPIRY_WORKER_ENABLED: bool = True
    EXPIRY_WORKER_INTERVAL_SECONDS: int = 30
    EXPIRY_WORKER_BATCH_SIZE: int = 50

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    @property
    def allowed_avatars_list(self) -> List[str]:
        return [a.strip() for a in self.ALLOWED_AVATARS.split(",") if a.strip()]

    @property
    def allowed_radii(self) -> List[int]:
        return [int(r.strip()) for r in self.ROOM_ALLOWED_RADII_METERS.split(",") if r.strip()]

    @property
    def allowed_durations(self) -> List[int]:
        return [int(d.strip()) for d in self.ROOM_ALLOWED_DURATIONS_HOURS.split(",") if d.strip()]

    @property
    def is_cookie_secure(self) -> bool:
        return self.APP_ENV == "production" or self.SESSION_COOKIE_SECURE

    @property
    def allowed_image_exts(self) -> Set[str]:
        return {e.strip().lower().lstrip(".") for e in self.ALLOWED_IMAGE_EXTENSIONS.split(",") if e.strip()}

    @property
    def allowed_video_exts(self) -> Set[str]:
        return {e.strip().lower().lstrip(".") for e in self.ALLOWED_VIDEO_EXTENSIONS.split(",") if e.strip()}

    @property
    def allowed_audio_exts(self) -> Set[str]:
        return {e.strip().lower().lstrip(".") for e in self.ALLOWED_AUDIO_EXTENSIONS.split(",") if e.strip()}

    @property
    def allowed_document_exts(self) -> Set[str]:
        base = {e.strip().lower().lstrip(".") for e in self.ALLOWED_DOCUMENT_EXTENSIONS.split(",") if e.strip()}
        if self.ALLOWED_OTHER_DOCUMENT_EXTENSIONS.strip():
            extra = {e.strip().lower().lstrip(".") for e in self.ALLOWED_OTHER_DOCUMENT_EXTENSIONS.split(",") if e.strip()}
            base.update(extra)
        return base

    @property
    def allowed_all_media_exts(self) -> Set[str]:
        return (
            self.allowed_image_exts
            | self.allowed_video_exts
            | self.allowed_audio_exts
            | self.allowed_document_exts
        )


@lru_cache()
def get_settings() -> Settings:
    return Settings()
