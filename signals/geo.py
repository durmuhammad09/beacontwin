"""Distances and shapes for matching events to places (pure functions)."""

import math
from typing import Iterable, Optional, Tuple

EARTH_RADIUS_KM = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def circle_from_points(points: Iterable[Tuple[float, float]], max_radius_km: float = 500.0) -> Optional[Tuple[float, float, float]]:
    """
    (latitude, longitude, radius_km) of a circle around the bounding box of (lat, lon) points: the simplified
    shape stored for polygons. The radius reaches the farthest corner, capped. None for no points.
    A box that crosses the antimeridian is handled by shifting longitudes into one continuous range.
    """

    pts = [(float(a), float(b)) for a, b in points]

    if not pts:
        return None

    lons = [b for _, b in pts]

    if max(lons) - min(lons) > 180:
        pts = [(a, b + 360 if b < 0 else b) for a, b in pts]

    lat_min, lat_max = min(a for a, _ in pts), max(a for a, _ in pts)
    lon_min, lon_max = min(b for _, b in pts), max(b for _, b in pts)
    lat, lon = (lat_min + lat_max) / 2, (lon_min + lon_max) / 2
    radius = max(haversine_km(lat, lon, a, b) for a in (lat_min, lat_max) for b in (lon_min, lon_max))

    if lon > 180:
        lon -= 360

    return round(lat, 5), round(lon, 5), round(min(radius, max_radius_km), 1)
