from flask import Blueprint, jsonify, render_template, request
from database.connection import run_query

price_estimator_bp = Blueprint("price_estimator", __name__)


@price_estimator_bp.route("/customer/estimate")
def estimate_page():
    return render_template("customer/estimate.html")


@price_estimator_bp.route("/customer/api/estimate")
def estimate_price():
    try:
        service_id = int(request.args.get("service_id", 0))
        qty = int(request.args.get("qty", 1))
    except ValueError:
        return jsonify({"error": "Invalid input"}), 400

    emergency = request.args.get("emergency") == "1"

    if service_id <= 0:
        return jsonify({"error": "Choose a service"}), 400
    if qty < 1 or qty > 20:
        return jsonify({"error": "Quantity must be between 1 and 20"}), 400

    service = run_query(
        """SELECT service_id, name, min_price, max_price, discount_pct,
                  emergency_pct, duration_mins
           FROM services WHERE service_id = %s AND is_active = 1""",
        (service_id,), fetch_one=True
    )
    if not service:
        return jsonify({"error": "Service not found"}), 404

    off = float(service["discount_pct"] or 0)
    unit_low = float(service["min_price"]) * (100 - off) / 100
    unit_high = float(service["max_price"]) * (100 - off) / 100

    low = unit_low * qty
    high = unit_high * qty

    surcharge_pct = float(service["emergency_pct"] or 0) if emergency else 0
    if surcharge_pct:
        low *= (100 + surcharge_pct) / 100
        high *= (100 + surcharge_pct) / 100

    return jsonify({
        "service_id": service["service_id"],
        "service_name": service["name"],
        "qty": qty,
        "emergency_applied": bool(surcharge_pct),
        "emergency_pct": surcharge_pct,
        "discount_pct": off,
        "low": round(low),
        "high": round(high),
        "price_text": f"₹{round(low):,} - ₹{round(high):,}",
        "duration_mins": service["duration_mins"],
        "note": "Final price is confirmed by the technician after inspection."
    })
