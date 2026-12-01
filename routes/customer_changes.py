from datetime import date, datetime, time, timedelta, timezone

from flask import Blueprint, jsonify, render_template, request, session
from database.connection import run_query

customer_changes_bp = Blueprint("customer_changes", __name__)

# ---- Business rules (change these numbers to match your policy) ----
IST = timezone(timedelta(hours=5, minutes=30))
FREE_CHANGE_HOURS = 6          # cancel or reschedule free if the slot is at least this far away
LATE_CANCEL_FEE_PCT = 10       # percent of service cost charged for a late cancellation
SLOT_MINUTES = 60
CHANGEABLE_STATUSES = ("Pending", "Confirmed")
CANCEL_REASONS = [
    "Plans changed",
    "Found another provider",
    "Booked by mistake",
    "Technician not suitable",
    "Other",
]


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------

def _logged_in_customer():
    if "user_id" not in session or session.get("role") != "customer":
        return None
    return session["user_id"]


def _to_time(value):
    """MySQL TIME comes back as timedelta or string; turn it into a time object."""
    if isinstance(value, timedelta):
        total = int(value.total_seconds())
        return time(total // 3600, (total % 3600) // 60)
    if isinstance(value, time):
        return value
    return datetime.strptime(str(value)[:5], "%H:%M").time()


def _owned_booking(booking_id, customer_id):
    return run_query(
        """SELECT b.booking_id, b.customer_id, b.technician_id, b.service_id,
                  b.booking_date, b.booking_time, b.service_cost, b.status,
                  s.name AS service_name
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           WHERE b.booking_id = %s AND b.customer_id = %s""",
        (booking_id, customer_id), fetch_one=True
    )


def _booking_datetime(booking):
    return datetime.combine(booking["booking_date"], _to_time(booking["booking_time"])).replace(tzinfo=IST)


def _hours_until(booking):
    return (_booking_datetime(booking) - datetime.now(IST)).total_seconds() / 3600


def _can_change(booking):
    return booking["status"] in CHANGEABLE_STATUSES and _hours_until(booking) > 0


def _cancel_fee(booking):
    if _hours_until(booking) >= FREE_CHANGE_HOURS:
        return 0.0
    return round(float(booking["service_cost"] or 0) * LATE_CANCEL_FEE_PCT / 100, 2)


def _available_slots(technician_id, slot_date, exclude_booking_id):
    """Free hourly slots for this technician on this date, based on their availability and existing bookings."""
    if not technician_id:
        return []

    # day_of_week must hold names like 'Monday'. If your table uses numbers, tell me and we'll adjust.
    weekday = slot_date.strftime("%A")
    windows = run_query(
        """SELECT start_time, end_time FROM technician_availability
           WHERE technician_id = %s AND day_of_week = %s AND available = 1""",
        (technician_id, weekday), fetch=True
    ) or []

    taken = run_query(
        """SELECT booking_time FROM bookings
           WHERE technician_id = %s AND booking_date = %s AND booking_id <> %s
             AND status NOT IN ('Cancelled', 'Completed')""",
        (technician_id, slot_date, exclude_booking_id), fetch=True
    ) or []
    taken_times = {_to_time(r["booking_time"]) for r in taken}

    now = datetime.now(IST).replace(tzinfo=None)
    slots = []
    for w in windows:
        cur = datetime.combine(slot_date, _to_time(w["start_time"]))
        end = datetime.combine(slot_date, _to_time(w["end_time"]))
        while cur + timedelta(minutes=SLOT_MINUTES) <= end:
            if cur.time() not in taken_times and cur > now:
                slots.append(cur.strftime("%H:%M"))
            cur += timedelta(minutes=SLOT_MINUTES)
    return sorted(set(slots))


def _log_history(booking_id, status, note, customer_id):
    run_query(
        """INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at)
           VALUES (%s, %s, %s, %s, NOW())""",
        (booking_id, status, note, customer_id)
    )


# ---------------------------------------------------------------
# Pages
# ---------------------------------------------------------------

@customer_changes_bp.route("/customer/bookings/manage")
def manage_page():
    if not _logged_in_customer():
        return jsonify({"error": "Please log in as a customer first"}), 401
    return render_template("customer/manage_bookings.html")


# ---------------------------------------------------------------
# API
# ---------------------------------------------------------------

@customer_changes_bp.route("/customer/api/my-bookings")
def my_bookings():
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    rows = run_query(
        """SELECT b.booking_id, b.booking_date, b.booking_time, b.service_cost, b.status,
                  b.technician_id, s.name AS service_name
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           WHERE b.customer_id = %s
           ORDER BY b.booking_date DESC, b.booking_time DESC""",
        (customer_id,), fetch=True
    ) or []

    result = []
    for r in rows:
        booking = dict(r)
        booking["booking_date"] = r["booking_date"].isoformat()
        booking["booking_time"] = _to_time(r["booking_time"]).strftime("%H:%M")
        booking["can_change"] = _can_change(r)
        result.append(booking)
    return jsonify(result)


@customer_changes_bp.route("/customer/api/bookings/<int:booking_id>/slots")
def reschedule_slots(booking_id):
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    booking = _owned_booking(booking_id, customer_id)
    if not booking:
        return jsonify({"error": "Booking not found"}), 404
    if not _can_change(booking):
        return jsonify({"error": "This booking can no longer be changed"}), 400

    try:
        slot_date = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        return jsonify({"error": "Pick a valid date"}), 400
    if slot_date < datetime.now(IST).date():
        return jsonify({"error": "Pick today or a later date"}), 400

    slots = _available_slots(booking["technician_id"], slot_date, booking_id)
    return jsonify({"date": slot_date.isoformat(), "slots": slots})


@customer_changes_bp.route("/customer/api/bookings/<int:booking_id>/cancel-preview")
def cancel_preview(booking_id):
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    booking = _owned_booking(booking_id, customer_id)
    if not booking:
        return jsonify({"error": "Booking not found"}), 404
    if not _can_change(booking):
        return jsonify({"error": "This booking can no longer be cancelled"}), 400

    fee = _cancel_fee(booking)
    return jsonify({
        "booking_id": booking_id,
        "service_name": booking["service_name"],
        "fee": fee,
        "free_cancel": fee == 0,
        "free_change_hours": FREE_CHANGE_HOURS,
        "late_fee_pct": LATE_CANCEL_FEE_PCT,
        "reasons": CANCEL_REASONS,
    })


@customer_changes_bp.route("/customer/api/bookings/<int:booking_id>/cancel", methods=["POST"])
def cancel_booking(booking_id):
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    data = request.get_json(silent=True) or {}
    reason = (data.get("reason") or "").strip()
    if reason not in CANCEL_REASONS:
        return jsonify({"error": "Choose a cancellation reason"}), 400
    if not data.get("confirm"):
        return jsonify({"error": "Please confirm the cancellation"}), 400

    booking = _owned_booking(booking_id, customer_id)
    if not booking:
        return jsonify({"error": "Booking not found"}), 404
    if not _can_change(booking):
        return jsonify({"error": "This booking can no longer be cancelled"}), 400

    fee = _cancel_fee(booking)
    run_query("UPDATE bookings SET status = 'Cancelled' WHERE booking_id = %s", (booking_id,))
    note = f"Cancelled by customer. Reason: {reason}. Late fee: Rs. {fee:.2f}"
    _log_history(booking_id, "Cancelled", note, customer_id)

    return jsonify({"ok": True, "fee": fee, "message": "Booking cancelled"})


@customer_changes_bp.route("/customer/api/bookings/<int:booking_id>/reschedule", methods=["POST"])
def reschedule_booking(booking_id):
    customer_id = _logged_in_customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    data = request.get_json(silent=True) or {}
    try:
        new_date = date.fromisoformat(data.get("date", ""))
        new_time = datetime.strptime(data.get("time", ""), "%H:%M").time()
    except ValueError:
        return jsonify({"error": "Pick a valid date and time"}), 400
    if not data.get("confirm"):
        return jsonify({"error": "Please confirm the new slot"}), 400

    booking = _owned_booking(booking_id, customer_id)
    if not booking:
        return jsonify({"error": "Booking not found"}), 404
    if not _can_change(booking):
        return jsonify({"error": "This booking can no longer be rescheduled"}), 400

    # Only offer slots the technician really has free
    free = _available_slots(booking["technician_id"], new_date, booking_id)
    if new_time.strftime("%H:%M") not in free:
        return jsonify({"error": "That slot is no longer available. Please pick another."}), 409

    old_when = f"{booking['booking_date'].isoformat()} {_to_time(booking['booking_time']).strftime('%H:%M')}"
    run_query(
        "UPDATE bookings SET booking_date = %s, booking_time = %s WHERE booking_id = %s",
        (new_date, new_time, booking_id)
    )
    note = f"Rescheduled by customer from {old_when} to {new_date.isoformat()} {new_time.strftime('%H:%M')}"
    _log_history(booking_id, booking["status"], note, customer_id)

    return jsonify({"ok": True, "message": "Booking rescheduled"})
