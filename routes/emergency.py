from flask import Blueprint, jsonify, render_template, request, session

from services.emergency import list_quotes, create_request, status_for

emergency_bp = Blueprint("emergency", __name__)


def _customer():
    if session.get("role") == "customer" and "user_id" in session:
        return session["user_id"]
    return None


@emergency_bp.route("/customer/emergency")
def emergency_page():
    if not _customer():
        return jsonify({"error": "Please log in as a customer first"}), 401
    return render_template("customer/emergency.html")


@emergency_bp.route("/customer/api/emergency/services")
def emergency_services():
    if not _customer():
        return jsonify({"error": "Please log in as a customer first"}), 401
    return jsonify(list_quotes())


@emergency_bp.route("/customer/api/emergency", methods=["POST"])
def emergency_create():
    customer_id = _customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    try:
        data = request.get_json(silent=True) or {}
        try:
            service_id = int(data.get("service_id") or 0)
            lat = float(data.get("latitude"))
            lng = float(data.get("longitude"))
        except (TypeError, ValueError):
            return jsonify({"error": "Choose a service and share your current location"}), 400
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            return jsonify({"error": "Your location is not valid. Try again."}), 400

        result = create_request(customer_id, service_id, lat, lng, data.get("address"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500

    if result["existing"]:
        message = "You already have an emergency request in progress."
    elif result["alerted"]:
        message = f"Request sent. {result['alerted']} nearby technician(s) alerted."
    else:
        message = "Request saved. No technician is free right now, so we keep searching."
    return jsonify({"ok": True, "message": message, **result})


'''@emergency_bp.route("/customer/api/emergency", methods=["POST"])
def emergency_create():
    customer_id = _customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    data = request.get_json(silent=True) or {}
    try:
        service_id = int(data.get("service_id") or 0)
        lat = float(data.get("latitude"))
        lng = float(data.get("longitude"))
    except (TypeError, ValueError):
        return jsonify({"error": "Choose a service and share your current location"}), 400
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return jsonify({"error": "Your location is not valid. Try again."}), 400

    try:
        result = create_request(customer_id, service_id, lat, lng, data.get("address"))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if result["existing"]:
        message = "You already have an emergency request in progress."
    elif result["alerted"]:
        message = f"Request sent. {result['alerted']} nearby technician(s) alerted."
    else:
        message = "Request saved. No technician is free right now, so we keep searching."
    return jsonify({"ok": True, "message": message, **result})'''


@emergency_bp.route("/customer/api/emergency/<int:booking_id>")
def emergency_status(booking_id):
    customer_id = _customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401
    status = status_for(booking_id, customer_id)
    if not status:
        return jsonify({"error": "Request not found"}), 404
    return jsonify(status)
