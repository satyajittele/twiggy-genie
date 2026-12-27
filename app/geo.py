"""Where people live, and how long food takes to reach them."""
import math

# Areas a user can pick as their address: name -> (lat, lng). The first one is the city's default.
AREAS: dict[str, dict[str, tuple[float, float]]] = {
    "Bengaluru": {
        "MG Road": (12.9756, 77.6068), "Indiranagar": (12.9784, 77.6408), "Koramangala": (12.9352, 77.6245),
        "Malleshwaram": (13.0031, 77.5643), "Jayanagar": (12.9308, 77.5838),
    },
    "Mumbai": {
        "Andheri East": (19.1136, 72.8697), "Bandra West": (19.0596, 72.8295), "Powai": (19.1176, 72.906),
        "Ghatkopar": (19.086, 72.9081), "Dadar": (19.0178, 72.8478),
    },
    "Delhi": {
        "Connaught Place": (28.6315, 77.2167), "Karol Bagh": (28.6519, 77.1909),
        "Lajpat Nagar": (28.5677, 77.2433), "Hauz Khas": (28.5494, 77.2001),
    },
    "Hyderabad": {
        "Himayatnagar": (17.402, 78.484), "Banjara Hills": (17.4126, 78.4482),
        "Secunderabad": (17.4399, 78.4983), "Charminar": (17.3616, 78.4747),
    },
    "Chennai": {
        "Egmore": (13.0732, 80.2609), "T. Nagar": (13.0418, 80.2341), "Mylapore": (13.0368, 80.2676),
        "Perambur": (13.121, 80.233),
    },
    "Pune": {
        "Shivajinagar": (18.5308, 73.8475), "Koregaon Park": (18.5362, 73.894),
        "Viman Nagar": (18.5679, 73.9143), "Swargate": (18.5018, 73.8636),
    },
}

CITY_ALIASES = {
    "bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai", "poona": "Pune",
}
RIDER_SPEED_KMPH = 25


def normalise_city(text: str) -> str | None:
    """"bangalore" -> "Bengaluru". Returns None for a city Twiggy does not serve."""
    key = text.strip().lower()
    return CITY_ALIASES.get(key) or next((city for city in AREAS if city.lower() == key), None)


def find_area(city: str, name: str | None) -> tuple[str, float, float]:
    areas = AREAS[city]
    chosen = name if name in areas else next(iter(areas))
    return chosen, *areas[chosen]


def distance_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Straight-line distance between two points (haversine formula)."""
    d_lat, d_lng = math.radians(lat2 - lat1), math.radians(lng2 - lng1)
    h = (math.sin(d_lat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lng / 2) ** 2)
    return 2 * 6371 * math.asin(math.sqrt(h))


def travel_minutes(km: float) -> int:
    return math.ceil(km / RIDER_SPEED_KMPH * 60)


def eta_minutes(prep_minutes: int, km: float) -> int:
    """Delivery ETA = prep time + distance-based travel time."""
    return prep_minutes + travel_minutes(km)
