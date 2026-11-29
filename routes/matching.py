from flask import Blueprint, request, jsonify, session

from database.connection import run_query
# If technician_matching.py is not inside the services/ folder, change this import.
from services.technician_matching import find_nearby_technicians, list_nearby_technicians

matching_bp = Blueprint("matching", __name__, url_prefix="/api/match")

DEFAULT_MAX_KM = 15


def _num(value, name, lo=None, hi=None):
    if value in (None, ""):
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ValueError(f"{name} is out of range")
    return v


def _saved_customer_location():
    """(lat, lon, city, pincode) from the signed-in customer's sign-up address."""
    if session.get("role") != "customer":
        return None, None, None, None
    try:
        me = run_query(
            "SELECT city, pincode, latitude, longitude FROM customers WHERE customer_id = %s",
            (session["user_id"],),
            fetch_one=True,
        )
    except Exception:          # address columns not added yet
        return None, None, None, None
    if not me:
        return None, None, None, None
    lat = float(me["latitude"]) if me.get("latitude") is not None else None
    lon = float(me["longitude"]) if me.get("longitude") is not None else None
    return lat, lon, (me.get("city") or "").strip() or None, (me.get("pincode") or "").strip() or None


# ---------------------------------------------------------------------------
# GET /api/match/nearby   ->   "technicians near me" (listing page)
#   optional: lat, lng, city, pincode, skill, max_km
#   with none of them, a signed-in customer's saved address is used
# ---------------------------------------------------------------------------
@matching_bp.route("/nearby", methods=["GET"])
def nearby():
    try:
        lat = _num(request.args.get("lat"), "lat", -90, 90)
        lon = _num(request.args.get("lng"), "lng", -180, 180)
        max_km = _num(request.args.get("max_km"), "max_km", 0.1, 500) or DEFAULT_MAX_KM
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    city = (request.args.get("city") or "").strip() or None
    pincode = (request.args.get("pincode") or "").strip() or None
    skill = (request.args.get("skill") or "").strip() or None
    source = "request"

    if (lat is None or lon is None) and not (city or pincode):
        lat, lon, city, pincode = _saved_customer_location()
        source = "saved_address"

    if (lat is None or lon is None) and not (city or pincode):
        return jsonify({
            "needs_location": True,
            "message": "Add your address or enter a pincode to see technicians near you.",
            "count": 0,
            "technicians": [],
        })

    results = list_nearby_technicians(
        customer_lat=lat, customer_lon=lon, customer_city=city, customer_pincode=pincode,
        skill=skill, max_distance_km=max_km,
    )
    return jsonify({
        "needs_location": False,
        "location_source": source,
        "count": len(results),
        "technicians": results,
    })


# ---------------------------------------------------------------------------
# POST /api/match/technicians   ->   best technicians for one service (booking)
# {
#   "service_id": 3, "date": "2026-10-10", "start_time": "10:00",
#   "lat": 14.68, "lng": 77.60, "city": "Anantapur", "pincode": "515001",
#   "budget": 800, "max_distance_km": 15, "limit": 10
# }
# lat/lng, city and pincode are all optional, but send at least one
# (a signed-in customer's saved address is used if none are sent)
# ---------------------------------------------------------------------------
@matching_bp.route("/technicians", methods=["POST"])
def match_for_service():
    data = request.get_json(force=True, silent=True) or {}

    if not data.get("service_id"):
        return jsonify({"error": "service_id is required"}), 400

    try:
        lat = _num(data.get("lat"), "lat", -90, 90)
        lon = _num(data.get("lng"), "lng", -180, 180)
        budget = _num(data.get("budget"), "budget", 0)
        max_km = _num(data.get("max_distance_km"), "max_distance_km", 0.1, 500) or DEFAULT_MAX_KM
        limit = int(_num(data.get("limit"), "limit", 1, 50) or 10)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    city = (data.get("city") or "").strip() or None
    pincode = (data.get("pincode") or "").strip() or None

    if (lat is None or lon is None) and not (city or pincode):
        lat, lon, city, pincode = _saved_customer_location()

    try:
        results = find_nearby_technicians(
            service_id=data["service_id"],
            customer_lat=lat, customer_lon=lon,
            customer_city=city, customer_pincode=pincode,
            customer_budget=budget,
            requested_day=data.get("day"),
            requested_date=data.get("date"),
            requested_time=data.get("start_time"),
            max_distance_km=max_km, limit=limit,
        )
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    return jsonify({"count": len(results), "technicians": results})
