import math
from typing import Optional, Tuple


# WGS-84 mean radius of Earth in meters
EARTH_RADIUS_METERS = 6371000.0


def haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculates great-circle distance between two geographic points on Earth
    using the Haversine formula.
    Returns distance in meters rounded to two decimal places.
    """
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
    )
    
    # Numerical safeguard to prevent domain errors with asin/sqrt
    a = min(1.0, max(0.0, a))
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    
    return round(EARTH_RADIUS_METERS * c, 2)


def validate_coordinates(latitude: float, longitude: float) -> Tuple[float, float]:
    """
    Validates geographic latitude (-90 to 90) and longitude (-180 to 180).
    Raises ValueError on invalid ranges.
    """
    if latitude is None or longitude is None:
        raise ValueError("Latitude and longitude must not be null.")

    try:
        lat = float(latitude)
        lon = float(longitude)
    except (ValueError, TypeError):
        raise ValueError("Latitude and longitude must be valid floating point numbers.")

    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"Latitude {lat} out of range [-90.0, 90.0].")

    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"Longitude {lon} out of range [-180.0, 180.0].")

    return lat, lon


def is_location_accuracy_acceptable(accuracy_meters: Optional[float], max_allowed_meters: float = 500.0) -> bool:
    """
    Evaluates whether reported GPS/browser accuracy is reliable enough for room interaction.
    If accuracy reading is too coarse (e.g. > 500m), access is rejected to prevent spoofing/drift.
    """
    if accuracy_meters is None:
        return True  # If client doesn't report accuracy, allow but calculate distance strictly
    if accuracy_meters < 0:
        return False
    return accuracy_meters <= max_allowed_meters


def is_point_in_zone(
    user_lat: float,
    user_lon: float,
    room_lat: float,
    room_lon: float,
    radius_meters: int
) -> Tuple[bool, float]:
    """
    Determines if user coordinates fall within the room's radius.
    Rule: distance_meters <= radius_meters.
    Returns: (is_inside: bool, distance_meters: float)
    """
    dist = haversine_distance(user_lat, user_lon, room_lat, room_lon)
    return (dist <= float(radius_meters)), dist
