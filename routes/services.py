from flask import Blueprint, jsonify, request
from database.connection import run_query

services_bp = Blueprint("services", __name__, url_prefix="/api/services")


@services_bp.route("", methods=["GET"])
def list_services():
    """Public catalog browse. Supports ?category=Electrical filtering."""
    category = request.args.get("category")
    if category:
        services = run_query(
            "SELECT * FROM services WHERE category = %s AND is_active = 1",
            (category,), fetch=True
        )
    else:
        services = run_query(
            "SELECT * FROM services WHERE is_active = 1", fetch=True
        )
    # Show the discounted price on the website.
    for s in services:
        off = s.get("discount_pct") or 0
        if off:
            low = float(s["min_price"]) * (100 - off) / 100
            high = float(s["max_price"]) * (100 - off) / 100
            s["price_range"] = f"₹{low:,.0f} - ₹{high:,.0f} ({off}% off)"
    return jsonify(services)


@services_bp.route("/<int:service_id>", methods=["GET"])
def get_service(service_id):
    service = run_query(
        "SELECT * FROM services WHERE service_id = %s", (service_id,), fetch_one=True
    )
    if not service:
        return jsonify({"error": "Service not found"}), 404
    return jsonify(service)


@services_bp.route("/categories", methods=["GET"])
def list_categories():
    rows = run_query("SELECT DISTINCT category FROM services WHERE is_active = 1", fetch=True)
    return jsonify([r["category"] for r in rows])
