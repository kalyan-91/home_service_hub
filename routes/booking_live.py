"""Live booking status timeline + customer <-> technician chat.

Endpoints (all need a signed-in user who belongs to the booking):
  GET  /api/booking-live/<id>                 booking summary, timeline, allowed actions
  POST /api/booking-live/<id>/status          {"status": "...", "note": "..."}
  GET  /api/booking-live/<id>/messages?after= chat messages newer than an id
  POST /api/booking-live/<id>/messages        {"body": "..."}

bookings.status only holds the coarse values (Pending, Confirmed, Completed,
Cancelled). The finer steps ("On the way", "In progress") are kept in the new
booking_status_history table, so the existing bookings table is not changed.
"""
from datetime import timedelta
from decimal import Decimal

from flask import Blueprint, request, jsonify, session

from database.connection import run_query

booking_live_bp = Blueprint("booking_live", __name__, url_prefix="/api/booking-live")

STEPS = ["Requested", "Confirmed", "On the way", "In progress", "Completed"]

# Step name -> value written to bookings.status
DB_STATUS = {
    "Requested": "Pending",
    "Confirmed": "Confirmed",
    "On the way": "Confirmed",
    "In progress": "Confirmed",
    "Completed": "Completed",
    "Cancelled": "Cancelled",
}
# bookings.status -> step name (used for bookings that have no history yet)
FROM_DB = {
    "pending": "Requested",
    "confirmed": "Confirmed",
    "completed": "Completed",
    "cancelled": "Cancelled",
    "canceled": "Cancelled",
}

TECH_NEXT = {
    "Requested": "Confirmed",
    "Confirmed": "On the way",
    "On the way": "In progress",
    "In progress": "Completed",
}
LABELS = {
    "Confirmed": "Accept booking",
    "On the way": "I'm on my way",
    "In progress": "Start work",
    "Completed": "Mark as completed",
}
TECH_CAN_CANCEL = {"Requested", "Confirmed", "On the way"}
CUSTOMER_CAN_CANCEL = {"Requested", "Confirmed"}

SUMMARY_FIELDS = [
    "booking_id", "service_id", "status", "scheduled_date", "scheduled_time",
    "booking_date", "booking_time", "address", "total_amount", "amount", "created_at",
]


# ---------------------------------------------------------------- helpers
def _err(message, status):
    return jsonify({"error": message}), status


def _plain(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    return value


def _load(booking_id):
    """Returns (booking, who, error_response). who = customer | technician | admin."""
    uid = session.get("user_id")
    if not uid:
        return None, None, _err("Please sign in first", 401)

    booking = run_query(
        "SELECT * FROM bookings WHERE booking_id = %s", (booking_id,), fetch_one=True
    )
    if not booking:
        return None, None, _err("Booking not found", 404)

    role = session.get("role")
    if role == "customer" and booking.get("customer_id") == uid:
        return booking, "customer", None
    if role == "technician" and booking.get("technician_id") == uid:
        return booking, "technician", None
    if role == "admin":
        return booking, "admin", None
    return None, None, _err("You don't have access to this booking", 403)


def _history(booking_id):
    return run_query(
        """SELECT status, note, created_at FROM booking_status_history
           WHERE booking_id = %s ORDER BY history_id""",
        (booking_id,), fetch=True,
    ) or []


def _current_step(booking, history):
    db_step = FROM_DB.get(str(booking.get("status") or "").lower(), "Requested")
    if db_step in ("Completed", "Cancelled"):      # final states always win
        return db_step
    if history:
        return history[-1]["status"]
    return db_step


def _timeline(booking, history, current):
    first_at = {}
    for h in history:
        first_at.setdefault(h["status"], _plain(h["created_at"]))
    first_at.setdefault("Requested", _plain(booking.get("created_at")))

    cancelled = current == "Cancelled"
    if cancelled:
        reached = [STEPS.index(h["status"]) for h in history if h["status"] in STEPS]
        idx = max(reached, default=0)
    else:
        idx = STEPS.index(current) if current in STEPS else 0

    steps = [
        {
            "name": name,
            "reached": i <= idx,
            "current": i == idx and not cancelled,
            "at": first_at.get(name),
        }
        for i, name in enumerate(STEPS)
    ]
    cancelled_at = first_at.get("Cancelled") if cancelled else None
    return steps, cancelled, cancelled_at


def _actions(who, current):
    out = []
    if who == "technician":
        nxt = TECH_NEXT.get(current)
        if nxt:
            out.append({"status": nxt, "label": LABELS[nxt], "kind": "primary"})
        if current in TECH_CAN_CANCEL:
            out.append({"status": "Cancelled", "label": "Decline / cancel booking", "kind": "danger"})
    elif who == "customer":
        if current in CUSTOMER_CAN_CANCEL:
            out.append({"status": "Cancelled", "label": "Cancel booking", "kind": "danger"})
    return out


def _counterpart(booking, who):
    if who == "customer":
        other, label = booking.get("technician_id"), "Technician"
    elif who == "technician":
        other, label = booking.get("customer_id"), "Customer"
    else:
        return None
    if not other:
        return None
    user = run_query("SELECT name FROM users WHERE user_id = %s", (other,), fetch_one=True)
    return {"id": other, "label": label, "name": user["name"] if user else None}


def _other_party_id(booking, who):
    return booking.get("technician_id") if who == "customer" else booking.get("customer_id")


def _notify(user_id, message):
    """Best effort: a failed notification must never break the booking update."""
    if not user_id:
        return
    try:
        run_query(
            "INSERT INTO notifications (user_id, type, message) VALUES (%s, %s, %s)",
            (user_id, "booking", message),
            commit=True,
        )
    except Exception as exc:
        print("booking_live: notification not saved:", exc)


# ---------------------------------------------------------------- routes
@booking_live_bp.route("/<int:booking_id>", methods=["GET"])
def get_booking(booking_id):
    booking, who, err = _load(booking_id)
    if err:
        return err

    history = _history(booking_id)
    current = _current_step(booking, history)
    steps, cancelled, cancelled_at = _timeline(booking, history, current)

    summary = {k: _plain(booking[k]) for k in SUMMARY_FIELDS if k in booking}
    if booking.get("service_id"):
        try:
            svc = run_query("SELECT name FROM services WHERE service_id = %s",
                            (booking["service_id"],), fetch_one=True)
            if svc:
                summary["service_name"] = svc["name"]
        except Exception:
            pass

    return jsonify({
        "booking": summary,
        "role": who,
        "current": current,
        "cancelled": cancelled,
        "cancelled_at": cancelled_at,
        "steps": steps,
        "actions": _actions(who, current),
        "counterpart": _counterpart(booking, who),
        "chat": {"open": not cancelled, "can_send": (who in ("customer", "technician")) and not cancelled},
    })


@booking_live_bp.route("/<int:booking_id>/status", methods=["POST"])
def set_status(booking_id):
    booking, who, err = _load(booking_id)
    if err:
        return err
    if who == "admin":
        return _err("Admins can't change booking progress here", 403)

    data = request.get_json(force=True, silent=True) or {}
    new = (data.get("status") or "").strip()
    note = (data.get("note") or "").strip()[:255] or None

    history = _history(booking_id)
    current = _current_step(booking, history)
    if new not in {a["status"] for a in _actions(who, current)}:
        return _err(f"You can't change this booking from '{current}' to '{new}'", 400)

    uid = session["user_id"]

    # First change on an older booking: record where it started, so the timeline stays complete
    if not history:
        run_query(
            "INSERT INTO booking_status_history (booking_id, status, note, changed_by) VALUES (%s, %s, %s, %s)",
            (booking_id, current, "Existing booking", None),
            commit=True,
        )

    run_query(
        "INSERT INTO booking_status_history (booking_id, status, note, changed_by) VALUES (%s, %s, %s, %s)",
        (booking_id, new, note, uid),
        commit=True,
    )

    try:
        run_query(
            "UPDATE bookings SET status = %s WHERE booking_id = %s",
            (DB_STATUS[new], booking_id),
            commit=True,
        )
    except Exception as exc:
        print("booking_live: bookings.status not updated:", exc)

    texts = {
        "Confirmed": "has been accepted by your technician",
        "On the way": "- your technician is on the way",
        "In progress": "- work has started",
        "Completed": "has been completed",
        "Cancelled": "was cancelled",
    }
    _notify(_other_party_id(booking, who), f"Booking #{booking_id} {texts.get(new, new)}")

    return jsonify({"message": "Status updated", "current": new})


@booking_live_bp.route("/<int:booking_id>/messages", methods=["GET"])
def list_messages(booking_id):
    booking, who, err = _load(booking_id)
    if err:
        return err
    try:
        after = int(request.args.get("after", 0))
    except ValueError:
        after = 0

    rows = run_query(
        """SELECT message_id, sender_id, body, created_at FROM booking_messages
           WHERE booking_id = %s AND message_id > %s
           ORDER BY message_id LIMIT 200""",
        (booking_id, after), fetch=True,
    ) or []
    uid = session["user_id"]
    return jsonify({"messages": [
        {
            "message_id": r["message_id"],
            "mine": r["sender_id"] == uid,
            "body": r["body"],
            "created_at": _plain(r["created_at"]),
        }
        for r in rows
    ]})


@booking_live_bp.route("/<int:booking_id>/messages", methods=["POST"])
def send_message(booking_id):
    booking, who, err = _load(booking_id)
    if err:
        return err
    if who == "admin":
        return _err("Admins can read this chat but not send messages", 403)

    current = _current_step(booking, _history(booking_id))
    if current == "Cancelled":
        return _err("This booking was cancelled, so the chat is closed", 400)

    data = request.get_json(force=True, silent=True) or {}
    body = (data.get("body") or "").strip()
    if not body:
        return _err("Type a message first", 400)
    if len(body) > 1000:
        return _err("Messages can be up to 1000 characters", 400)

    uid = session["user_id"]
    last = run_query(
        "SELECT sender_id FROM booking_messages WHERE booking_id = %s ORDER BY message_id DESC LIMIT 1",
        (booking_id,), fetch_one=True,
    )

    message_id = run_query(
        "INSERT INTO booking_messages (booking_id, sender_id, body) VALUES (%s, %s, %s)",
        (booking_id, uid, body),
        commit=True,
    )

    # Notify only at the start of a run of messages, so the inbox isn't flooded
    if not last or last["sender_id"] != uid:
        _notify(_other_party_id(booking, who), f"New message about booking #{booking_id}")

    return jsonify({"message": "Sent", "message_id": message_id}), 201
