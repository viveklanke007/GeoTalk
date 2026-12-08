# ZoneTalk (GeoTalk)

ZoneTalk is a location-based temporary discussion platform designed for college campuses, hackathons, workshops, seminars, conferences, and public events.

## Tech Stack
- **Backend:** Python (FastAPI, Uvicorn)
- **Database:** MongoDB Community Edition (with MongoDB aggregation & schema validation)
- **Real-Time:** WebSockets (Python)
- **Frontend:** Vanilla HTML5, CSS3, Vanilla JavaScript (No heavy frameworks; lightweight, mobile-responsive UI)
- **Security:** Argon2id password hashing, HttpOnly session cookies, CSRF protection, Haversine server-side geofencing
- **Media:** Pillow for safe image processing, thumbnail generation, and magic-byte MIME validation

---

## Architecture & Features

- **Geofenced Temporary Rooms:**
  - Dynamic room creation with server-side radius and duration validation.
  - Server-side Haversine geodesic calculation ensuring users are physically within the room boundary.
  - Automatic outside-zone warnings and grace period deactivation.
- **Real-Time Ephemeral Discussion:**
  - WebSocket messaging with typing indicators, soft message deletion, and live broadcast.
  - Interactive live polls with single-vote enforcement.
  - Rich media attachments (images, audio, documents) with client-side and server-side validation.
- **Community Moderation & Reporting:**
  - User reporting system with automated threshold protection.
  - Host moderation panel allowing 15-minute read-only restrictions with countdown UI and reason notifications.
- **Automated Lifecycle Expiration:**
  - Background worker that continuously expires overdue rooms and scrubs ephemeral location telemetry.

---

## Architectural Notes & Deployments

1. **In-Memory WebSocket ConnectionManager:**
   - Active room connections are managed in memory for ultra-low latency, zero external broker dependency, and reliable local broadcasts.
   - For horizontal scaling across multiple worker instances, an external publish/subscribe message broker (e.g., Redis Pub/Sub) can be plugged in.

2. **Geolocation Privacy & Ephemeral Telemetry:**
   - Client GPS coordinates (latitude, longitude, accuracy) are evaluated strictly server-side.
   - During room expiry and cleanup, sensitive member coordinates are scrubbed to preserve privacy.

3. **Timezone Handling:**
   - All server operations use UTC timestamps for consistency across database records and room expiration schedules.

---

## Environment Setup Instructions

### Prerequisites
1. **Python 3.12+**
2. **MongoDB Community Edition 7.0+ / 8.0+** running on `127.0.0.1:27017`

### Virtual Environment & Dependencies
```powershell
# Create virtual environment
python -m venv .venv

# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt
```

### Environment Configuration
Copy `.env.example` to `.env`:
```powershell
copy .env.example .env
```
Ensure your MongoDB URL and settings match your local environment:
```env
MONGODB_URL=mongodb://127.0.0.1:27017
MONGODB_DB_NAME=geotalk_db
SECRET_KEY=your_generated_secret_key_here
```

### Running the Application
```powershell
python run.py
```
Or directly with Uvicorn:
```powershell
.\.venv\Scripts\uvicorn.exe app.main:app --reload --host 127.0.0.1 --port 8000
```

Access the application in your browser at:
`http://127.0.0.1:8000`
