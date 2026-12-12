from flask import Blueprint, jsonify, render_template, request, session

from database.connection import run_query

customer_ratings_bp = Blueprint("customer_ratings", __name__)


def _customer():
    if session.get("role") == "customer" and "user_id" in session:
        return session["user_id"]
    return None


def _fmt_date(value):
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


@customer_ratings_bp.route("/customer/ratings")
def ratings_page():
    if not _customer():
        return jsonify({"error": "Please log in as a customer first"}), 401
    return render_template("customer/ratings.html")


@customer_ratings_bp.route("/customer/api/ratings")
def list_ratings():
    customer_id = _customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    rows = run_query(
        """SELECT b.booking_id, b.booking_date, s.name AS service_name,
                  u.name AS technician_name, rv.rating, rv.review_text
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           LEFT JOIN users u ON u.user_id = b.technician_id
           LEFT JOIN reviews rv ON rv.booking_id = b.booking_id
           WHERE b.customer_id = %s
             AND b.status = 'Completed'
             AND b.technician_id IS NOT NULL
           ORDER BY b.booking_date DESC, b.booking_id DESC""",
        (customer_id,), fetch=True
    ) or []

    return jsonify([{
        "booking_id": r["booking_id"],
        "service": r["service_name"],
        "technician": r["technician_name"] or "Technician",
        "date": _fmt_date(r["booking_date"]),
        "rating": r["rating"],
        "review": r["review_text"] or "",
    } for r in rows])


@customer_ratings_bp.route("/customer/api/ratings/<int:booking_id>", methods=["POST"])
def save_rating(booking_id):
    customer_id = _customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    data = request.get_json(silent=True) or {}
    try:
        rating = int(data.get("rating"))
    except (TypeError, ValueError):
        return jsonify({"error": "Choose a rating from 1 to 5 stars"}), 400
    if not 1 <= rating <= 5:
        return jsonify({"error": "Choose a rating from 1 to 5 stars"}), 400
    review = (data.get("review") or "").strip()[:1000] or None

    job = run_query(
        """SELECT technician_id FROM bookings
           WHERE booking_id = %s AND customer_id = %s
             AND status = 'Completed' AND technician_id IS NOT NULL""",
        (booking_id, customer_id), fetch_one=True
    )
    if not job:
        return jsonify({"error": "You can rate only your completed jobs"}), 404

    existing = run_query(
        "SELECT review_id FROM reviews WHERE booking_id = %s",
        (booking_id,), fetch_one=True
    )
    if existing:
        run_query(
            """UPDATE reviews SET rating = %s, review_text = %s, review_date = NOW()
               WHERE booking_id = %s""",
            (rating, review, booking_id), commit=True
        )
        message = "Your review has been updated"
    else:
        run_query(
            """INSERT INTO reviews (booking_id, customer_id, technician_id, rating, review_text, review_date)
               VALUES (%s, %s, %s, %s, %s, NOW())""",
            (booking_id, customer_id, job["technician_id"], rating, review), commit=True
        )
        message = "Thank you for your review"

    return jsonify({"ok": True, "message": message})
