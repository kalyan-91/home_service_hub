import math
import secrets
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, render_template, request, session
from database.connection import run_query
from services.assignment import auto_assign

remote_booking_bp = Blueprint("remote_booking", __name__)

IST = timezone(timedelta(hours=5, minutes=30))
ARRIVAL_RADIUS_M = 200          # technician must be within this distance of the booking point
MAX_SECRET_ATTEMPTS = 5         # after this many wrong codes, the job is locked
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I to avoid confusion
RELATIONSHIPS = ["Family member", "Friend", "Neighbour", "Tenant", "Employee", "Caretaker", "Other"]
ASSIGNABLE_STATUSES = ("Confirmed", "Assigned")
ACTIVE_STATUSES = ("Pending", "Confirmed", "Assigned", "In Progress")


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------

def _customer():
    if session.get("role") == "customer" and "user_id" in session:
        return session["user_id"]
    return None


def _technician():
    if session.get("role") == "technician" and "user_id" in session:
        return session["user_id"]
    return None


def _login_error(role):
    return jsonify({"error": f"Please log in as a {role} first"}), 401


def _haversine_m(lat1, lon1, lat2, lon2):
    radius = 6371000
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _new_secret_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def _log_event(booking_id, actor, event_type, details=""):
    run_query(
        """INSERT INTO verification_events (booking_id, actor, event_type, details, created_at)
           VALUES (%s, %s, %s, %s, NOW())""",
        (booking_id, actor, event_type, details),
        commit=True
    )


def _events(booking_id, limit=50):
    rows = run_query(
        """SELECT actor, event_type, details, created_at FROM verification_events
           WHERE booking_id = %s ORDER BY event_id DESC LIMIT %s""",
        (booking_id, limit), fetch=True
    ) or []
    return [{"actor": r["actor"], "event": r["event_type"], "details": r["details"],
             "at": str(r["created_at"])[:16]} for r in rows]


def _receiver(receiver_id):
    return run_query(
        """SELECT receiver_id, full_name, relationship, phone FROM authorized_receivers
           WHERE receiver_id = %s""",
        (receiver_id,), fetch_one=True
    )


def _latest_approval(booking_id):
    return run_query(
        """SELECT request_id, presented_name, presented_phone, status, created_at
           FROM approval_requests WHERE booking_id = %s ORDER BY request_id DESC LIMIT 1""",
        (booking_id,), fetch_one=True
    )


def _remote_booking(booking_id, customer_id=None, technician_id=None):
    """Loads a remote booking, only if it belongs to the logged-in customer or technician."""
    where = ["b.booking_id = %s"]
    params = [booking_id]
    if customer_id is not None:
        where.append("b.customer_id = %s")
        params.append(customer_id)
    if technician_id is not None:
        where.append("b.technician_id = %s")
        params.append(technician_id)

    return run_query(
        f"""SELECT b.booking_id, b.customer_id, b.technician_id, b.booking_date, b.booking_time,
                   b.status, b.service_cost, s.name AS service_name,
                   rb.latitude, rb.longitude, rb.address_text, rb.receiver_id, rb.secret_code,
                   rb.failed_attempts, rb.arrived_at, rb.arrival_distance_m,
                   rb.receiver_verified_by, rb.presented_name, rb.presented_phone,
                   rb.technician_confirmed_at, rb.started_at
            FROM bookings b
            JOIN services s ON s.service_id = b.service_id
            JOIN remote_bookings rb ON rb.booking_id = b.booking_id
            WHERE {' AND '.join(where)}""",
        tuple(params), fetch_one=True
    )


def _fmt_date(value):
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _fmt_time(value):
    return str(value)[:5]


# ---------------------------------------------------------------
# Pages
# ---------------------------------------------------------------

@remote_booking_bp.route("/customer/remote")
def customer_remote_page():
    if not _customer():
        return _login_error("customer")
    return render_template("customer/remote.html", relationships=RELATIONSHIPS)


@remote_booking_bp.route("/technician/remote")
def technician_remote_page():
    if not _technician():
        return _login_error("technician")
    return render_template("technician/remote.html")


# ---------------------------------------------------------------
# Customer: authorized receivers
# ---------------------------------------------------------------

@remote_booking_bp.route("/customer/api/receivers", methods=["GET"])
def list_receivers():
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")
    rows = run_query(
        """SELECT receiver_id, full_name, relationship, phone FROM authorized_receivers
           WHERE customer_id = %s AND is_active = 1 ORDER BY full_name""",
        (customer_id,), fetch=True
    ) or []
    return jsonify(rows)


@remote_booking_bp.route("/customer/api/receivers", methods=["POST"])
def add_receiver():
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")

    data = request.get_json(silent=True) or {}
    name = (data.get("full_name") or "").strip()
    relationship = (data.get("relationship") or "").strip()
    phone = "".join(ch for ch in str(data.get("phone") or "") if ch.isdigit())

    if len(name) < 2:
        return jsonify({"error": "Enter the person's full name"}), 400
    if relationship not in RELATIONSHIPS:
        return jsonify({"error": "Choose a relationship"}), 400
    if len(phone) < 10:
        return jsonify({"error": "Enter a valid 10-digit phone number"}), 400

    run_query(
        """INSERT INTO authorized_receivers (customer_id, full_name, relationship, phone, is_active, created_at)
           VALUES (%s, %s, %s, %s, 1, NOW())""",
        (customer_id, name, relationship, phone[-10:]),
        commit=True
    )
    return jsonify({"ok": True, "message": "Authorized person saved"})


@remote_booking_bp.route("/customer/api/receivers/<int:receiver_id>/remove", methods=["POST"])
def remove_receiver(receiver_id):
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")
    run_query(
        "UPDATE authorized_receivers SET is_active = 0 WHERE receiver_id = %s AND customer_id = %s",
        (receiver_id, customer_id),
        commit=True
    )
    return jsonify({"ok": True, "message": "Removed"})


# ---------------------------------------------------------------
# Customer: remote booking
# ---------------------------------------------------------------

@remote_booking_bp.route("/customer/api/remote-bookings", methods=["POST"])
def create_remote_booking():
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")

    data = request.get_json(silent=True) or {}
    try:
        service_id = int(data.get("service_id") or 0)
        receiver_id = int(data.get("receiver_id") or 0)
        lat = float(data.get("latitude"))
        lng = float(data.get("longitude"))
        booking_date = date.fromisoformat(data.get("date") or "")
        booking_time = datetime.strptime(data.get("time") or "", "%H:%M").time()
    except (TypeError, ValueError):
        return jsonify({"error": "Please fill in the service, date, time, person and location"}), 400

    address = (data.get("address") or "").strip()[:255]
    source = "gps" if data.get("location_source") == "gps" else "map"

    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return jsonify({"error": "Pick a valid location on the map"}), 400
    if booking_date < datetime.now(IST).date():
        return jsonify({"error": "Pick today or a later date"}), 400

    owned_receiver = run_query(
        "SELECT receiver_id FROM authorized_receivers WHERE receiver_id = %s AND customer_id = %s AND is_active = 1",
        (receiver_id, customer_id), fetch_one=True
    )
    if not owned_receiver:
        return jsonify({"error": "Choose one of your authorized people"}), 400

    service = run_query(
        "SELECT min_price, discount_pct FROM services WHERE service_id = %s AND is_active = 1",
        (service_id,), fetch_one=True
    )
    if not service:
        return jsonify({"error": "Choose a valid service"}), 400
    cost = round(float(service["min_price"]) * (100 - float(service["discount_pct"] or 0)) / 100, 2)

    run_query(
        """INSERT INTO bookings (customer_id, technician_id, service_id, location, booking_date,
                                 booking_time, service_cost, status, created_at)
           VALUES (%s, NULL, %s, %s, %s, %s, %s, 'Pending', NOW())""",
        (customer_id, service_id, address or f"{lat:.5f}, {lng:.5f}", booking_date, booking_time, cost),
        commit=True
    )
    # Find the booking we just created (the newest Pending booking for this customer)
    new_booking = run_query(
        """SELECT booking_id FROM bookings WHERE customer_id = %s AND service_id = %s
           AND booking_date = %s AND booking_time = %s AND status = 'Pending'
           ORDER BY booking_id DESC LIMIT 1""",
        (customer_id, service_id, booking_date, booking_time), fetch_one=True
    )
    booking_id = new_booking["booking_id"]

    run_query(
        """INSERT INTO remote_bookings (booking_id, latitude, longitude, address_text, location_source,
                                        receiver_id, secret_code, failed_attempts)
           VALUES (%s, %s, %s, %s, %s, %s, %s, 0)""",
        (booking_id, lat, lng, address, source, receiver_id, _new_secret_code()),
        commit=True
    )
    _log_event(booking_id, "customer", "booking_created",
               f"Location set by {source}. Authorized person: {receiver_id}")

    technician_id = auto_assign(booking_id)
    if technician_id:
        message = "Booking created and sent to a nearby technician."
    else:
        message = "Booking created. No technician is free right now, so our team will assign one."
    return jsonify({"ok": True, "booking_id": booking_id, "message": message})
    
@remote_booking_bp.route("/customer/api/remote-bookings", methods=["GET"])
def list_remote_bookings():
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")
    try:
        rows = run_query(
            """SELECT b.booking_id, b.booking_date, b.booking_time, b.status, s.name AS service_name,
                      rb.address_text, rb.arrived_at, rb.receiver_verified_by
               FROM bookings b
               JOIN services s ON s.service_id = b.service_id
               JOIN remote_bookings rb ON rb.booking_id = b.booking_id
               WHERE b.customer_id = %s
               ORDER BY b.booking_date DESC, b.booking_time DESC""",
            (customer_id,), fetch=True
        ) or []
        return jsonify([{
            "booking_id": r["booking_id"], "service_name": r["service_name"],
            "booking_date": _fmt_date(r["booking_date"]), "booking_time": _fmt_time(r["booking_time"]),
            "status": r["status"], "address": r["address_text"],
            "technician_arrived": r["arrived_at"] is not None,
            "receiver_verified": r["receiver_verified_by"] is not None,
        } for r in rows])
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500

@remote_booking_bp.route("/customer/api/remote-bookings/<int:booking_id>", methods=["GET"])
def customer_booking_detail(booking_id):
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")

    b = _remote_booking(booking_id, customer_id=customer_id)
    if not b:
        return jsonify({"error": "Booking not found"}), 404

    receiver = _receiver(b["receiver_id"])
    technician = None
    if b["technician_id"]:
        technician = run_query("SELECT name FROM users WHERE user_id = %s",
                               (b["technician_id"],), fetch_one=True)

    arrived = b["arrived_at"] is not None
    confirmed = b["technician_confirmed_at"] is not None
    show_code = arrived and confirmed and b["started_at"] is None

    pending = run_query(
        """SELECT request_id, presented_name, presented_phone, status, created_at
           FROM approval_requests WHERE booking_id = %s AND status = 'Pending'""",
        (booking_id,), fetch=True
    ) or []

    return jsonify({
        "booking_id": booking_id,
        "service_name": b["service_name"],
        "booking_date": _fmt_date(b["booking_date"]),
        "booking_time": _fmt_time(b["booking_time"]),
        "status": b["status"],
        "address": b["address_text"],
        "latitude": float(b["latitude"]),
        "longitude": float(b["longitude"]),
        "receiver": {"name": receiver["full_name"], "relationship": receiver["relationship"]} if receiver else None,
        "technician": {"name": technician["name"] if technician else None,
                       "arrived": arrived,
                       "distance_m": b["arrival_distance_m"]},
        "can_confirm_technician": arrived and not confirmed,
        "technician_confirmed": confirmed,
        "secret_code": b["secret_code"] if show_code else None,
        "secret_note": ("Share this code with your technician to start the job."
                        if show_code else
                        "The code appears after your technician arrives and you confirm their identity."),
        "started": b["started_at"] is not None,
        "pending_approvals": [{"request_id": p["request_id"], "name": p["presented_name"],
                               "phone": p["presented_phone"], "created_at": str(p["created_at"])[:16]}
                              for p in pending],
        "history": _events(booking_id),
    })


@remote_booking_bp.route("/customer/api/remote-bookings/<int:booking_id>/confirm-technician", methods=["POST"])
def customer_confirm_technician(booking_id):
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")

    b = _remote_booking(booking_id, customer_id=customer_id)
    if not b:
        return jsonify({"error": "Booking not found"}), 404
    if b["arrived_at"] is None:
        return jsonify({"error": "The technician has not arrived yet"}), 400
    if b["technician_confirmed_at"] is not None:
        return jsonify({"ok": True, "message": "Already confirmed"})

    data = request.get_json(silent=True) or {}
    if not data.get("confirm"):
        return jsonify({"error": "Please confirm the technician's identity"}), 400

    run_query("UPDATE remote_bookings SET technician_confirmed_at = NOW() WHERE booking_id = %s",
              (booking_id,), commit=True)
    _log_event(booking_id, "customer", "technician_confirmed", "Customer confirmed the technician's identity")
    return jsonify({"ok": True, "message": "Thank you. Your code is now shown on this page."})


@remote_booking_bp.route("/customer/api/approvals", methods=["GET"])
def customer_pending_approvals():
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")
    rows = run_query(
        """SELECT ar.request_id, ar.booking_id, ar.presented_name, ar.presented_phone, ar.created_at,
                  s.name AS service_name
           FROM approval_requests ar
           JOIN bookings b ON b.booking_id = ar.booking_id
           JOIN services s ON s.service_id = b.service_id
           WHERE b.customer_id = %s AND ar.status = 'Pending'
           ORDER BY ar.request_id DESC""",
        (customer_id,), fetch=True
    ) or []
    return jsonify([{**r, "created_at": str(r["created_at"])[:16]} for r in rows])


@remote_booking_bp.route("/customer/api/approvals/<int:request_id>/decide", methods=["POST"])
def customer_decide_approval(request_id):
    customer_id = _customer()
    if not customer_id:
        return _login_error("customer")

    data = request.get_json(silent=True) or {}
    decision = data.get("decision")
    if decision not in ("approve", "deny"):
        return jsonify({"error": "Choose approve or deny"}), 400

    req = run_query(
        """SELECT ar.request_id, ar.booking_id, ar.presented_name, ar.presented_phone, ar.status
           FROM approval_requests ar
           JOIN bookings b ON b.booking_id = ar.booking_id
           WHERE ar.request_id = %s AND b.customer_id = %s""",
        (request_id, customer_id), fetch_one=True
    )
    if not req:
        return jsonify({"error": "Request not found"}), 404
    if req["status"] != "Pending":
        return jsonify({"error": "This request has already been answered"}), 400

    if decision == "approve":
        run_query("UPDATE approval_requests SET status = 'Approved', responded_at = NOW() WHERE request_id = %s",
                  (request_id,), commit=True)
        run_query(
            """UPDATE remote_bookings SET receiver_verified_by = 'approved_other',
                      presented_name = %s, presented_phone = %s WHERE booking_id = %s""",
            (req["presented_name"], req["presented_phone"], req["booking_id"]),
            commit=True
        )
        _log_event(req["booking_id"], "customer",
                   "approval_approved", f"Approved {req['presented_name']} as the person present")
        return jsonify({"ok": True, "message": "Approved"})

    run_query("UPDATE approval_requests SET status = 'Denied', responded_at = NOW() WHERE request_id = %s",
              (request_id,), commit=True)
    _log_event(req["booking_id"], "customer", "approval_denied",
               f"Denied {req['presented_name']} as the person present")
    return jsonify({"ok": True, "message": "Denied. The technician will not start the job with this person."})


# ---------------------------------------------------------------
# Technician: remote jobs
# ---------------------------------------------------------------

@remote_booking_bp.route("/technician/api/remote-jobs", methods=["GET"])
def technician_jobs():
    tech_id = _technician()
    if not tech_id:
        return _login_error("technician")

    rows = run_query(
        """SELECT b.booking_id, b.booking_date, b.booking_time, b.status, s.name AS service_name,
                  rb.latitude, rb.longitude, rb.address_text, rb.receiver_id,
                  rb.arrived_at, rb.receiver_verified_by, rb.presented_name, rb.presented_phone,
                  rb.technician_confirmed_at, rb.started_at, rb.failed_attempts
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           JOIN remote_bookings rb ON rb.booking_id = b.booking_id
           WHERE b.technician_id = %s AND b.status IN ('Confirmed', 'Assigned', 'In Progress')
           ORDER BY b.booking_date, b.booking_time""",
        (tech_id,), fetch=True
    ) or []

    jobs = []
    for r in rows:
        receiver = _receiver(r["receiver_id"])
        approval = _latest_approval(r["booking_id"])
        lat, lng = float(r["latitude"]), float(r["longitude"])
        jobs.append({
            "booking_id": r["booking_id"],
            "service_name": r["service_name"],
            "booking_date": _fmt_date(r["booking_date"]),
            "booking_time": _fmt_time(r["booking_time"]),
            "status": r["status"],
            "address": r["address_text"],
            "latitude": lat,
            "longitude": lng,
            "navigate_url": f"https://www.google.com/maps/dir/?api=1&destination={lat},{lng}",
            "receiver": {"name": receiver["full_name"], "relationship": receiver["relationship"],
                         "phone": receiver["phone"]} if receiver else None,
            "arrived": r["arrived_at"] is not None,
            "receiver_verified_by": r["receiver_verified_by"],
            "presented_name": r["presented_name"],
            "customer_confirmed": r["technician_confirmed_at"] is not None,
            "started": r["started_at"] is not None,
            "attempts_left": MAX_SECRET_ATTEMPTS - int(r["failed_attempts"] or 0),
            "approval": ({"status": approval["status"], "name": approval["presented_name"],
                          "created_at": str(approval["created_at"])[:16]} if approval else None),
            "history": _events(r["booking_id"]),
        })
    return jsonify(jobs)


@remote_booking_bp.route("/technician/api/remote-jobs/<int:booking_id>/arrive", methods=["POST"])
def technician_arrive(booking_id):
    tech_id = _technician()
    if not tech_id:
        return _login_error("technician")

    b = _remote_booking(booking_id, technician_id=tech_id)
    if not b:
        return jsonify({"error": "Job not found"}), 404
    if b["status"] not in ASSIGNABLE_STATUSES:
        return jsonify({"error": "This job is not ready to start"}), 400

    data = request.get_json(silent=True) or {}
    try:
        lat = float(data.get("latitude"))
        lng = float(data.get("longitude"))
    except (TypeError, ValueError):
        return jsonify({"error": "Your location is needed. Allow location access and try again."}), 400

    distance = _haversine_m(lat, lng, float(b["latitude"]), float(b["longitude"]))
    distance_m = int(round(distance))

    if distance > ARRIVAL_RADIUS_M:
        _log_event(booking_id, "technician", "arrival_rejected",
                   f"{distance_m} m from the booking point (limit {ARRIVAL_RADIUS_M} m)")
        return jsonify({"error": f"You are {distance_m} m away. Arrive within {ARRIVAL_RADIUS_M} m to check in.",
                        "distance_m": distance_m}), 400

    run_query(
        """UPDATE remote_bookings SET arrived_at = NOW(), arrival_lat = %s, arrival_lng = %s,
                  arrival_distance_m = %s WHERE booking_id = %s""",
        (lat, lng, distance_m, booking_id),
        commit=True
    )
    _log_event(booking_id, "technician", "arrival_checked", f"Checked in {distance_m} m from the address")
    return jsonify({"ok": True, "distance_m": distance_m,
                    "message": "Arrival recorded. Now check the person present."})


@remote_booking_bp.route("/technician/api/remote-jobs/<int:booking_id>/receiver-present", methods=["POST"])
def technician_registered_receiver(booking_id):
    tech_id = _technician()
    if not tech_id:
        return _login_error("technician")

    b = _remote_booking(booking_id, technician_id=tech_id)
    if not b:
        return jsonify({"error": "Job not found"}), 404
    if b["arrived_at"] is None:
        return jsonify({"error": "Check in on arrival first"}), 400

    receiver = _receiver(b["receiver_id"])
    run_query("UPDATE remote_bookings SET receiver_verified_by = 'registered' WHERE booking_id = %s",
              (booking_id,), commit=True)
    _log_event(booking_id, "technician", "receiver_verified",
               f"Registered person present: {receiver['full_name'] if receiver else 'unknown'}")
    return jsonify({"ok": True, "message": "Registered person verified."})


@remote_booking_bp.route("/technician/api/remote-jobs/<int:booking_id>/request-approval", methods=["POST"])
def technician_request_approval(booking_id):
    tech_id = _technician()
    if not tech_id:
        return _login_error("technician")

    b = _remote_booking(booking_id, technician_id=tech_id)
    if not b:
        return jsonify({"error": "Job not found"}), 404
    if b["arrived_at"] is None:
        return jsonify({"error": "Check in on arrival first"}), 400

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    phone = "".join(ch for ch in str(data.get("phone") or "") if ch.isdigit())
    if len(name) < 2:
        return jsonify({"error": "Enter the name of the person present"}), 400
    if len(phone) < 10:
        return jsonify({"error": "Enter their 10-digit phone number"}), 400

    pending = run_query(
        "SELECT request_id FROM approval_requests WHERE booking_id = %s AND status = 'Pending'",
        (booking_id,), fetch_one=True
    )
    if pending:
        return jsonify({"error": "An approval request is already waiting for the customer"}), 409

    run_query(
        """INSERT INTO approval_requests (booking_id, technician_id, presented_name, presented_phone, status, created_at)
           VALUES (%s, %s, %s, %s, 'Pending', NOW())""",
        (booking_id, tech_id, name, phone[-10:]),
        commit=True
    )
    _log_event(booking_id, "technician", "approval_requested",
               f"Someone else is present: {name}. Waiting for the customer.")
    return jsonify({"ok": True, "message": "Request sent to the customer. Wait for their answer."})


@remote_booking_bp.route("/technician/api/remote-jobs/<int:booking_id>/start", methods=["POST"])
def technician_start_job(booking_id):
    tech_id = _technician()
    if not tech_id:
        return _login_error("technician")

    b = _remote_booking(booking_id, technician_id=tech_id)
    if not b:
        return jsonify({"error": "Job not found"}), 404
    if b["status"] not in ASSIGNABLE_STATUSES:
        return jsonify({"error": "This job cannot be started right now"}), 400
    if b["arrived_at"] is None:
        return jsonify({"error": "Check in on arrival first"}), 400
    if b["receiver_verified_by"] is None:
        return jsonify({"error": "Verify the person present, or get the customer's approval, first"}), 400
    if b["technician_confirmed_at"] is None:
        return jsonify({"error": "The customer has not confirmed your identity yet"}), 400
    if int(b["failed_attempts"] or 0) >= MAX_SECRET_ATTEMPTS:
        return jsonify({"error": "Too many wrong codes. Contact support to unlock this job."}), 423

    data = request.get_json(silent=True) or {}
    entered = "".join(str(data.get("code") or "").split()).upper()
    if not entered:
        return jsonify({"error": "Enter the booking code from the customer"}), 400

    if not secrets.compare_digest(b["secret_code"], entered):
        run_query("UPDATE remote_bookings SET failed_attempts = failed_attempts + 1 WHERE booking_id = %s",
                  (booking_id,), commit=True)
        left = MAX_SECRET_ATTEMPTS - (int(b["failed_attempts"] or 0) + 1)
        _log_event(booking_id, "technician", "code_wrong", f"Wrong code entered. {left} attempts left.")
        return jsonify({"error": f"Wrong code. {left} attempts left."}), 400

    run_query("UPDATE remote_bookings SET started_at = NOW() WHERE booking_id = %s", (booking_id,), commit=True)
    run_query("UPDATE bookings SET status = 'In Progress' WHERE booking_id = %s", (booking_id,), commit=True)
    run_query(
        """INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at)
           VALUES (%s, 'In Progress', 'Job started with booking code (remote verification)', %s, NOW())""",
        (booking_id, tech_id),
        commit=True
    )
    _log_event(booking_id, "technician", "job_started", "Booking code accepted. Job is In Progress.")
    return jsonify({"ok": True, "message": "Job started"})
