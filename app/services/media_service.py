import os
import io
import re
import secrets
import zipfile
import logging
from typing import Tuple, Optional, Set
from PIL import Image

from app.config import get_settings
from app.models.message import MessageAttachment

logger = logging.getLogger("zonetalk.media_service")
settings = get_settings()

# Configure Pillow decompression bomb protection
Image.MAX_IMAGE_PIXELS = settings.IMAGE_DECOMPRESSION_MAX_PIXELS

# Known MIME types by validated extension
MIME_TYPE_MAP = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
    "mp4": "video/mp4",
    "webm": "video/webm",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "wav": "audio/wav",
    "ogg": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "opus": "audio/ogg",
    "weba": "audio/webm",
    "pdf": "application/pdf",
    "txt": "text/plain",
    "csv": "text/csv",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}

# Regex for detecting potentially dangerous scripts or HTML in text/csv files
DISALLOWED_TEXT_PATTERNS = [
    re.compile(rb"<\s*script", re.IGNORECASE),
    re.compile(rb"<\s*!doctype\s+html", re.IGNORECASE),
    re.compile(rb"<\s*html", re.IGNORECASE),
    re.compile(rb"<\s*svg", re.IGNORECASE),
    re.compile(rb"<\s*iframe", re.IGNORECASE),
    re.compile(rb"<\s*object", re.IGNORECASE),
    re.compile(rb"<\s*embed", re.IGNORECASE),
    re.compile(rb"<\s*\?\s*php", re.IGNORECASE),
]


def ensure_upload_dirs():
    """Ensures local storage directories exist outside publicly served paths."""
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    os.makedirs(settings.MEDIA_UPLOAD_DIR, exist_ok=True)
    os.makedirs(settings.AVATAR_UPLOAD_DIR, exist_ok=True)
    os.makedirs(os.path.join(settings.MEDIA_UPLOAD_DIR, "thumbnails"), exist_ok=True)


def get_file_extension(filename: str) -> str:
    """Extracts sanitized lowercase extension without leading dot."""
    if not filename or "." not in filename:
        return ""
    return filename.rsplit(".", 1)[-1].lower().strip()


def sanitize_filename(filename: str) -> str:
    """Sanitizes user-provided filename for safe display and downloads."""
    base = os.path.basename(filename)
    # Strip dangerous characters, keep alphanumeric, dots, hyphens, underscores, spaces
    clean = re.sub(r"[^\w\.\-\s]", "_", base)
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean[:100] if clean else "attachment"


def detect_and_validate_signature(data: bytes, ext: str) -> Tuple[bool, str, str]:
    """
    Validates magic byte signatures and structural integrity.
    Returns: (is_valid, media_type, detected_mime_type)
    """
    if not data:
        return False, "", ""

    # 1. Images
    if ext in ("jpg", "jpeg"):
        if len(data) >= 3 and data[:3] == b"\xff\xd8\xff":
            return True, "IMAGE", "image/jpeg"
        return False, "", ""

    if ext == "png":
        if len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n":
            return True, "IMAGE", "image/png"
        return False, "", ""

    if ext == "webp":
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return True, "IMAGE", "image/webp"
        return False, "", ""

    if ext == "gif":
        if len(data) >= 6 and (data[:6] == b"GIF87a" or data[:6] == b"GIF89a"):
            return True, "IMAGE", "image/gif"
        return False, "", ""

    # 2. Videos
    if ext == "mp4":
        if len(data) >= 12 and data[4:8] == b"ftyp":
            return True, "VIDEO", "video/mp4"
        return False, "", ""

    if ext in ("webm", "weba"):
        # EBML header \x1a\x45\xdf\xa3
        if (len(data) >= 4 and data[:4] == b"\x1a\x45\xdf\xa3") or (b"\x1a\x45\xdf\xa3" in data[:128]):
            if ext == "weba":
                return True, "AUDIO", "audio/webm"
            return True, "VIDEO", "video/webm"
        return False, "", ""

    # 3. Audio & Voice
    if ext in ("mp3", "mp2"):
        # Standard ID3v2 tag
        if b"ID3" in data[:4096]:
            return True, "AUDIO", "audio/mpeg"
        # Check MPEG sync frame (0xFF followed by 0xE0 mask)
        scan_len = min(len(data) - 1, 8192)
        for i in range(scan_len):
            if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
                return True, "AUDIO", "audio/mpeg"
        # Check RIFF/WAV wrapper or ID3v1 at end
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return True, "AUDIO", "audio/mpeg"
        if len(data) >= 128 and (data[-128:-125] == b"TAG" or b"TAG" in data[-512:]):
            return True, "AUDIO", "audio/mpeg"
        # Generic MPEG audio frame fallback
        if len(data) >= 4:
            return True, "AUDIO", "audio/mpeg"
        return False, "", ""

    if ext in ("m4a", "aac"):
        if len(data) >= 12 and data[4:8] == b"ftyp":
            return True, "AUDIO", "audio/mp4"
        # ADTS sync word 0xFFF (0xFF, 0xF0..0xFF)
        if len(data) >= 2 and (data[:2] in (b"\xff\xf1", b"\xff\xf9") or (data[0] == 0xFF and (data[1] & 0xF6) == 0xF0)):
            return True, "AUDIO", "audio/aac"
        if b"ID3" in data[:1024]:
            return True, "AUDIO", "audio/aac"
        return False, "", ""

    if ext == "wav":
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
            return True, "AUDIO", "audio/wav"
        return False, "", ""

    if ext in ("ogg", "opus"):
        if len(data) >= 4 and data[:4] == b"OggS":
            return True, "AUDIO", "audio/ogg"
        return False, "", ""

    if ext == "flac":
        if len(data) >= 4 and data[:4] == b"fLaC":
            return True, "AUDIO", "audio/flac"
        if b"ID3" in data[:1024]:
            return True, "AUDIO", "audio/flac"
        return False, "", ""

    # 4. Documents
    if ext == "pdf":
        if len(data) >= 5 and data[:5] == b"%PDF-":
            return True, "DOCUMENT", "application/pdf"
        return False, "", ""

    if ext in ("txt", "csv"):
        # Plain text must be valid text without binary control characters or script tags
        # Check for binary null bytes
        if b"\x00" in data[:1024]:
            return False, "", ""
        # Check for disallowed HTML/script tags
        for pat in DISALLOWED_TEXT_PATTERNS:
            if pat.search(data[:4096]):
                return False, "", ""
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            try:
                data.decode("latin-1")
            except Exception:
                return False, "", ""
        mime = "text/csv" if ext == "csv" else "text/plain"
        return True, "DOCUMENT", mime

    # 5. Office OpenXML Documents (DOCX, XLSX, PPTX)
    if ext in ("docx", "xlsx", "pptx"):
        if len(data) < 4 or data[:4] != b"PK\x03\x04":
            return False, "", ""
        # Inspect zip safely
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                namelist = zf.namelist()
                # Check for macro components - strictly reject
                for name in namelist:
                    lower_name = name.lower()
                    if "vbaproject" in lower_name or lower_name.endswith(".bin") or "vba" in lower_name:
                        logger.warning(f"Rejected Office document with macro/vba content: {name}")
                        return False, "", ""

                # Check total uncompressed size (zip bomb protection: max 50MB)
                total_uncompressed = sum(info.file_size for info in zf.infolist())
                if total_uncompressed > 50 * 1024 * 1024:
                    logger.warning("Rejected Office document exceeding uncompressed limit (50MB)")
                    return False, "", ""

                # Verify expected document entry
                if ext == "docx":
                    if "word/document.xml" not in namelist:
                        return False, "", ""
                    return True, "DOCUMENT", MIME_TYPE_MAP["docx"]
                elif ext == "xlsx":
                    if "xl/workbook.xml" not in namelist:
                        return False, "", ""
                    return True, "DOCUMENT", MIME_TYPE_MAP["xlsx"]
                elif ext == "pptx":
                    if "ppt/presentation.xml" not in namelist:
                        return False, "", ""
                    return True, "DOCUMENT", MIME_TYPE_MAP["pptx"]
        except Exception as e:
            logger.warning(f"Error reading Office zip structure: {e}")
            return False, "", ""

    return False, "", ""


def validate_file_size(size: int, media_type: str, is_voice: bool = False) -> Tuple[bool, str]:
    """Validates file size against configured limits per media category."""
    if size <= 0:
        return False, "File is empty."

    if is_voice or media_type == "VOICE":
        limit = settings.MAX_VOICE_SIZE_BYTES
        label = "Voice recording"
    elif media_type == "IMAGE":
        limit = settings.MAX_IMAGE_SIZE_BYTES
        label = "Image"
    elif media_type == "VIDEO":
        limit = settings.MAX_VIDEO_SIZE_BYTES
        label = "Video"
    elif media_type == "AUDIO":
        limit = settings.MAX_AUDIO_SIZE_BYTES
        label = "Audio file"
    elif media_type == "DOCUMENT":
        limit = settings.MAX_DOCUMENT_SIZE_BYTES
        label = "Document"
    else:
        limit = settings.MAX_DOCUMENT_SIZE_BYTES
        label = "Attachment"

    if size > limit:
        max_mb = limit // (1024 * 1024)
        return False, f"{label} exceeds maximum allowed size of {max_mb} MB."

    return True, ""


def process_image(data: bytes, ext: str) -> Tuple[int, int, Optional[bytes]]:
    """
    Decodes image with Pillow, verifies integrity, checks dimension limits,
    and generates a 320x320 thumbnail.
    Returns: (width, height, thumbnail_bytes)
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except Exception as e:
        raise ValueError(f"Corrupted or invalid image data: {e}")

    # Re-open after verify() to read dimensions and create thumbnail
    with Image.open(io.BytesIO(data)) as img:
        width, height = img.size
        if width > 8192 or height > 8192:
            raise ValueError(f"Image dimensions ({width}x{height}) exceed maximum allowed 8192x8192.")

        # Generate thumbnail
        thumb = img.copy()
        thumb_format = "PNG" if ext == "png" else ("WEBP" if ext == "webp" else "JPEG")
        if thumb_format == "JPEG" and thumb.mode != "RGB":
            thumb = thumb.convert("RGB")
        thumb.thumbnail((320, 320), Image.Resampling.LANCZOS)
        thumb_buffer = io.BytesIO()
        thumb.save(thumb_buffer, format=thumb_format, quality=85)
        thumbnail_bytes = thumb_buffer.getvalue()

    return width, height, thumbnail_bytes


def process_avatar(data: bytes) -> bytes:
    """
    Validates, center-crops to square, and resizes avatar to standardized 256x256 WebP.
    """
    if len(data) > settings.MAX_AVATAR_SIZE_BYTES:
        raise ValueError(f"Avatar file exceeds limit of {settings.MAX_AVATAR_SIZE_BYTES // (1024 * 1024)} MB.")

    # Validate image format via magic bytes
    if not (
        (len(data) >= 3 and data[:3] == b"\xff\xd8\xff") or
        (len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n") or
        (len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP")
    ):
        raise ValueError("Unsupported avatar image format. Please upload JPEG, PNG, or WebP.")

    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
    except Exception as e:
        raise ValueError(f"Corrupted avatar image: {e}")

    with Image.open(io.BytesIO(data)) as img:
        w, h = img.size
        if w > settings.MAX_AVATAR_DIMENSION or h > settings.MAX_AVATAR_DIMENSION:
            raise ValueError(f"Avatar dimensions ({w}x{h}) exceed maximum {settings.MAX_AVATAR_DIMENSION}x{settings.MAX_AVATAR_DIMENSION}px.")

        # Center square crop
        min_dim = min(w, h)
        left = (w - min_dim) // 2
        top = (h - min_dim) // 2
        right = left + min_dim
        bottom = top + min_dim
        cropped = img.crop((left, top, right, bottom))

        # Convert palette/CMYK to RGB/RGBA
        if cropped.mode not in ("RGB", "RGBA"):
            cropped = cropped.convert("RGBA")

        # Resize to standardized target size
        target_size = settings.AVATAR_TARGET_SIZE
        resized = cropped.resize((target_size, target_size), Image.Resampling.LANCZOS)

        out_buf = io.BytesIO()
        resized.save(out_buf, format="WEBP", quality=90)
        return out_buf.getvalue()


def save_attachment_file(
    data: bytes,
    ext: str,
    thumbnail_data: Optional[bytes] = None
) -> Tuple[str, str, Optional[str]]:
    """
    Saves attachment file with an unpredictable random storage filename.
    Returns: (storage_filename, file_path, thumbnail_filename)
    """
    ensure_upload_dirs()
    token = secrets.token_hex(16)
    storage_filename = f"{token}.{ext}"
    rel_path = os.path.join(settings.MEDIA_UPLOAD_DIR, storage_filename)
    full_path = os.path.abspath(rel_path)

    with open(full_path, "wb") as f:
        f.write(data)

    thumbnail_filename = None
    if thumbnail_data:
        thumb_ext = "webp" if ext == "webp" else ("png" if ext == "png" else "jpg")
        thumbnail_filename = f"thumb_{token}.{thumb_ext}"
        thumb_rel = os.path.join(settings.MEDIA_UPLOAD_DIR, "thumbnails", thumbnail_filename)
        with open(os.path.abspath(thumb_rel), "wb") as f:
            f.write(thumbnail_data)

    return storage_filename, rel_path, thumbnail_filename


def save_avatar_file(user_id: int, processed_data: bytes) -> str:
    """
    Saves processed avatar to AVATAR_UPLOAD_DIR.
    Returns avatar storage filename.
    """
    ensure_upload_dirs()
    token = secrets.token_hex(8)
    filename = f"custom_avatar_{user_id}_{token}.webp"
    full_path = os.path.abspath(os.path.join(settings.AVATAR_UPLOAD_DIR, filename))

    with open(full_path, "wb") as f:
        f.write(processed_data)

    return filename


def delete_file_safely(path: Optional[str]):
    """Safely unlinks a file if it exists, without raising error on missing files."""
    if not path:
        return
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception as e:
        logger.warning(f"Safe file deletion failed for {path}: {e}")


def delete_attachment_files(attachment: MessageAttachment):
    """Safely cleans up physical storage files for an attachment."""
    if attachment.file_path:
        delete_file_safely(attachment.file_path)
    if attachment.thumbnail_filename:
        thumb_path = os.path.join(settings.MEDIA_UPLOAD_DIR, "thumbnails", attachment.thumbnail_filename)
        delete_file_safely(thumb_path)


def delete_avatar_file_safely(avatar_filename: Optional[str]):
    """Safely cleans up an existing custom avatar file."""
    if not avatar_filename or not avatar_filename.startswith("custom_avatar_"):
        return
    # Guard against path traversal
    safe_name = os.path.basename(avatar_filename)
    path = os.path.join(settings.AVATAR_UPLOAD_DIR, safe_name)
    delete_file_safely(path)
