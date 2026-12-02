from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, render_template, request, session
from database.connection import run_query

customer_warranty_bp = Blueprint("customer_warranty", __name__)

IST = timezone(timedelta(hours=5, minutes=30))
WARRANTY_SUBJECT = "Warranty claim"
OPEN_STATUSES = ("Open", "In Review")
MIN_DESCRIPTION_LENGTH = 10


def _logged_in_customer():
    if "user_id" not in session or session.get("role") != "customer":
        return None
    return session["user_id"]


def _today():
    return datetime.now(IST).date()


@customer_warranty_bp.route("/customer/warranty")
def warranty_page():
    if not _logged_in_customer():
        return jsonify({"error": "Please log in as a customer first"}), 401
    return render_template("customer/warranty.html")


@customer_warranty_bp.route("/customer/api/warranties")
def list_warranties():
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    rows = run_query(
        """SELECT b.booking_id, b.booking_date, s.name AS service_name, s.warranty_days,
                  (SELECT COUNT(*) FROM complaints c
                    WHERE c.booking_id = b.booking_id
                      AND c.subject = %s
                      AND c.status IN ('Open', 'In Review')) AS open_claims
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           WHERE b.customer_id = %s
             AND b.status = 'Completed'
             AND s.warranty_days > 0
           ORDER BY b.booking_date DESC""",
        (WARRANTY_SUBJECT, customer_id), fetch=True
    ) or []

    today = _today()
    result = []
    for r in rows:
        ends = r["booking_date"] + timedelta(days=int(r["warranty_days"]))
        result.append({
            "booking_id": r["booking_id"],
            "service_name": r["service_name"],
            "booking_date": r["booking_date"].isoformat(),
            "warranty_days": int(r["warranty_days"]),
            "warranty_ends": ends.isoformat(),
            "active": ends >= today,
            "open_claim": r["open_claims"] > 0,
        })
    return jsonify(result)


@customer_warranty_bp.route("/customer/api/warranties/<int:booking_id>/claim", methods=["POST"])
def submit_claim(booking_id):
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    data = request.get_json(silent=True) or {}
    description = (data.get("description") or "").strip()
    if len(description) < MIN_DESCRIPTION_LENGTH:
        return jsonify({"error": "Please describe the problem in at least 10 characters"}), 400

    booking = run_query(
        """SELECT b.booking_id, b.booking_date, b.status, s.name AS service_name, s.warranty_days
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           WHERE b.booking_id = %s AND b.customer_id = %s""",
        (booking_id, customer_id), fetch_one=True
    )
    if not booking:
        return jsonify({"error": "Booking not found"}), 404
    if booking["status"] != "Completed" or int(booking["warranty_days"] or 0) <= 0:
        return jsonify({"error": "This booking has no warranty"}), 400

    ends = booking["booking_date"] + timedelta(days=int(booking["warranty_days"]))
    if ends < _today():
        return jsonify({"error": "The warranty for this booking has expired"}), 400

    existing = run_query(
        """SELECT COUNT(*) AS n FROM complaints
           WHERE booking_id = %s AND subject = %s AND status IN ('Open', 'In Review')""",
        (booking_id, WARRANTY_SUBJECT), fetch_one=True
    )
    if existing and existing["n"] > 0:
        return jsonify({"error": "A warranty claim for this booking is already open"}), 409

    run_query(
        """INSERT INTO complaints (customer_id, booking_id, subject, description, status, created_at)
           VALUES (%s, %s, %s, %s, 'Open', NOW())""",
        (customer_id, booking_id, WARRANTY_SUBJECT, f"[{booking['service_name']}] {description}")
    )
    return jsonify({"ok": True, "message": "Warranty claim submitted. We will contact you soon."})
