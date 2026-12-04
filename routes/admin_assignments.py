import math
import re
from datetime import timedelta
from functools import wraps

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session

from database.connection import run_query

admin_assignments_bp = Blueprint("admin_assignments", __name__)

CLOSED = ("completed", "cancelled")
VERIFIED = ("verified", "approved")
# Words that do not help to tell one skill from another.
COMMON_WORDS = {"repair", "repairs", "service", "services", "servicing", "technician",
                "installation", "and", "work"}


# ---- Small helpers ----------------------------------------------------------
def skill_words(text):
    """'Electrician' and 'Electrical' both become {'elect'}."""
    words = re.findall(r"[a-z]+", str(text or "").lower())
    return {w[:5] for w in words if len(w) > 1 and w not in COMMON_WORDS}


def minutes(value):
    """Turn a database TIME value into minutes after midnight."""
    if value is None or value == "":
        return None
    if isinstance(value, timedelta):
        return int(value.total_seconds() // 60)
    if hasattr(value, "hour"):
        return value.hour * 60 + value.minute
    h, m = str(value).split(":")[:2]
    return int(h) * 60 + int(m)


def distance_km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    a1, o1, a2, o2 = (math.radians(float(v)) for v in (lat1, lon1, lat2, lon2))
    h = (math.sin((a2 - a1) / 2) ** 2
         + math.cos(a1) * math.cos(a2) * math.sin((o2 - o1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(h))


def home_for(booking, homes):
    """Pick the customer's home that matches the booking location."""
    mine = [h for h in homes if h["customer_id"] == booking["customer_id"]]
    place = str(booking["location"] or "").lower()
    for key in ("address", "pincode", "city"):
        found = [h for h in mine if h[key] and str(h[key]).lower() in place]
        if len(found) == 1:
            return found[0]
    return mine[0] if len(mine) == 1 else None


# ---- Data -------------------------------------------------------------------
def load_data():
    return {
        "bookings": run_query(
            "SELECT b.booking_id, b.customer_id, b.technician_id, b.booking_date, "
            "b.booking_time, b.location, b.status, s.name AS service, s.category, "
            "s.required_skill, s.duration_mins, c.name AS customer "
            "FROM bookings b "
            "LEFT JOIN service_requests r ON r.request_id = b.request_id "
            "LEFT JOIN services s ON s.service_id = COALESCE(b.service_id, r.service_id) "
            "LEFT JOIN users c ON c.user_id = b.customer_id "
            "ORDER BY b.booking_date, b.booking_time", fetch=True),
        # Verification comes from technician_profiles, the same place the dashboard and
        # the document approvals use. Location and area come from technicians when present.
        "technicians": run_query(
            "SELECT p.user_id AS technician_id, u.name, t.service_area, t.latitude, t.longitude, "
            "p.verified AS verification_status "
            "FROM technician_profiles p "
            "JOIN users u ON u.user_id = p.user_id "
            "LEFT JOIN technicians t ON t.technician_id = p.user_id", fetch=True),
        "skills": run_query(
            "SELECT technician_id, skill_category FROM technician_skills", fetch=True),
        # Working hours come from technician_hours, the table the dashboard saves to.
        "slots": run_query(
            "SELECT technician_id, day_of_week, start_time, end_time, is_on AS available "
            "FROM technician_hours", fetch=True),
        "ratings": run_query(
            "SELECT technician_id, AVG(rating) AS rating, COUNT(*) AS reviews "
            "FROM reviews GROUP BY technician_id", fetch=True),
        "homes": run_query(
            "SELECT customer_id, address, city, pincode, latitude, longitude FROM homes",
            fetch=True),
        "log": run_query(
            "SELECT booking_id, technician_id, result FROM technician_assignments",
            fetch=True),
    }


def is_open(booking):
    return str(booking["status"] or "").lower() not in CLOSED


# ---- Scoring ----------------------------------------------------------------
def available_at(tid, booking, start, data):
    """True if the technician works on that day and time.
    No saved hours means the dashboard default applies: Monday to Saturday, 09:00 to 18:00."""
    day = booking["booking_date"].strftime("%A").lower()
    mine = [s for s in data["slots"] if s["technician_id"] == tid]
    if not mine:
        if day == "sunday":
            return False
        return start is None or 540 <= start < 1080
    for s in mine:
        if str(s["day_of_week"]).lower() != day or not s["available"]:
            continue
        begin, end = minutes(s["start_time"]), minutes(s["end_time"])
        if start is None or begin is None or end is None or begin <= start < end:
            return True
    return False


def evaluate(booking, tech, data):
    """Score one technician for one booking. 'problems' lists why auto-assign skips them."""
    tid = tech["technician_id"]
    problems = []

    # Skills: a technician with no skills listed can take any service.
    needed = skill_words(booking["required_skill"]) | skill_words(booking["category"])
    my_skills = [s for s in data["skills"] if s["technician_id"] == tid]
    if my_skills and needed:
        has = set().union(*(skill_words(s["skill_category"]) for s in my_skills))
        if not needed & has:
            problems.append("Skill does not match")

    date, start = booking["booking_date"], minutes(booking["booking_time"])
    length = int(booking["duration_mins"] or 60)
    if date:
        if not available_at(tid, booking, start, data):
            problems.append("Not available at that time")

        for other in data["bookings"]:
            if (other["technician_id"] == tid and other["booking_id"] != booking["booking_id"]
                    and other["booking_date"] == date and is_open(other)):
                t = minutes(other["booking_time"])
                other_length = int(other["duration_mins"] or 60)
                if start is None or t is None or (start < t + other_length and t < start + length):
                    problems.append("Already booked at that time")
                    break
    else:
        problems.append("Booking has no date")

    if any(r["booking_id"] == booking["booking_id"] and r["technician_id"] == tid
           and r["result"] == "Rejected" for r in data["log"]):
        problems.append("Rejected this booking")

    home = home_for(booking, data["homes"])
    km = None
    if home:
        km = distance_km(home["latitude"], home["longitude"],
                         tech["latitude"], tech["longitude"])

    # Score out of 100: distance 50, rating 40, same area 10.
    review = next((r for r in data["ratings"] if r["technician_id"] == tid), None)
    rating = float(review["rating"]) if review else None
    area = str(tech["service_area"] or "").strip().lower()
    same_area = bool(area) and area in str(booking["location"] or "").lower()
    score = (rating if rating is not None else 3.5) / 5 * 40
    if km is not None:
        score += max(0, 1 - km / 30) * 50
    if same_area:
        score += 10

    return {
        "id": tid,
        "name": tech["name"],
        "km": None if km is None else round(km, 1),
        "rating": None if rating is None else round(rating, 1),
        "score": round(score),
        "problems": problems,
    }


def rank(booking, data):
    """All verified technicians: suitable ones first, highest score first."""
    people = [evaluate(booking, t, data) for t in data["technicians"]
              if str(t["verification_status"] or "").lower() in VERIFIED]
    return sorted(people, key=lambda p: (bool(p["problems"]), -p["score"], str(p["name"])))


# ---- Changes ----------------------------------------------------------------
def log_result(data, booking_id, technician_id, result, by):
    run_query(
        "INSERT INTO technician_assignments (booking_id, technician_id, result, assigned_by) "
        "VALUES (%s, %s, %s, %s)", (booking_id, technician_id, result, by), commit=True)
    data["log"].append(
        {"booking_id": booking_id, "technician_id": technician_id, "result": result})


def assign(data, booking, technician_id, by):
    run_query(
        """UPDATE bookings
           SET technician_id = %s,
               status = 'Assigned'
           WHERE booking_id = %s""",
        (technician_id, booking["booking_id"]),
        commit=True
    )

    booking["technician_id"] = technician_id
    booking["status"] = "Assigned"

    log_result(data, booking["booking_id"], technician_id, "Assigned", by)
    try:
        run_query(
            "INSERT INTO notifications (user_id, message, type) VALUES (%s, %s, %s)",
            (technician_id, f"New job assigned: booking #{booking['booking_id']}", "booking"),
            commit=True)
    except Exception:
        current_app.logger.exception("Could not send the notification")


def auto_pick(data, booking, by="auto"):
    """Assign the best suitable technician. Returns that person, or None."""
    best = next((p for p in rank(booking, data)
                 if not p["problems"] and p["id"] != booking["technician_id"]), None)
    if best:
        assign(data, booking, best["id"], by)
    return best


# ---- Routes -----------------------------------------------------------------
def admin_api(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            return jsonify({"error": "Admin access only"}), 403
        try:
            return view(*args, **kwargs)
        except Exception as e:
            current_app.logger.exception("Assignment failed")
            return jsonify({"error": str(e)}), 500
    return wrapper


def find_open(data, booking_id):
    return next((b for b in data["bookings"]
                 if b["booking_id"] == booking_id and is_open(b)), None)


NOT_OPEN = "This booking is not open any more"


@admin_assignments_bp.route("/admin/assignments")
def assignments_page():
    if session.get("role") != "admin":
        return redirect("/admin/login")
    return render_template("admin/admin_assignments.html")


@admin_assignments_bp.route("/admin/api/assignments")
@admin_api
def assignments_list():
    data = load_data()
    names = {t["technician_id"]: t["name"] for t in data["technicians"]}
    result = []
    for b in data["bookings"]:
        if not is_open(b):
            continue
        t = minutes(b["booking_time"])
        result.append({
            "id": b["booking_id"],
            "customer": b["customer"],
            "service": b["service"] or "Not specified",
            "location": b["location"],
            "date": b["booking_date"].strftime("%a, %d %b %Y") if b["booking_date"] else "No date",
            "time": "" if t is None else f"{t // 60:02d}:{t % 60:02d}",
            "status": b["status"],
            "technician_id": b["technician_id"],
            "technician": names.get(b["technician_id"]),
            "candidates": rank(b, data),
        })
    return jsonify(result)


@admin_assignments_bp.route("/admin/api/assignments/<int:booking_id>/auto", methods=["POST"])
@admin_api
def assign_auto(booking_id):
    data = load_data()
    booking = find_open(data, booking_id)
    if not booking:
        return jsonify({"error": NOT_OPEN}), 404
    best = auto_pick(data, booking)
    if not best:
        return jsonify({"error": "No suitable technician found. Assign one manually."}), 409
    return jsonify({"message": f"Assigned to {best['name']}"})


@admin_assignments_bp.route("/admin/api/assignments/auto-all", methods=["POST"])
@admin_api
def assign_all():
    data = load_data()
    waiting = [b for b in data["bookings"] if is_open(b) and not b["technician_id"]]
    done = sum(1 for b in waiting if auto_pick(data, b))
    return jsonify({"message": f"Assigned {done} of {len(waiting)} unassigned bookings"})


@admin_assignments_bp.route("/admin/api/assignments/<int:booking_id>/manual", methods=["POST"])
@admin_api
def assign_manual(booking_id):
    data = load_data()
    booking = find_open(data, booking_id)
    if not booking:
        return jsonify({"error": NOT_OPEN}), 404
    chosen = (request.get_json(silent=True) or {}).get("technician_id")
    person = next((p for p in rank(booking, data) if str(p["id"]) == str(chosen)), None)
    if not person:
        return jsonify({"error": "Choose a verified technician"}), 400
    assign(data, booking, person["id"], "admin")
    return jsonify({"message": f"Assigned to {person['name']}"})


@admin_assignments_bp.route("/admin/api/assignments/<int:booking_id>/reject", methods=["POST"])
@admin_api
def reject_and_next(booking_id):
    data = load_data()
    booking = find_open(data, booking_id)
    if not booking:
        return jsonify({"error": NOT_OPEN}), 404
    if not booking["technician_id"]:
        return jsonify({"error": "No technician is assigned yet"}), 400
    log_result(data, booking_id, booking["technician_id"], "Rejected", "admin")
    best = auto_pick(data, booking, "fallback")
    if best:
        return jsonify({"message": f"Moved to next technician: {best['name']}"})
    try:
        run_query("UPDATE bookings SET technician_id = NULL, status = 'Pending' WHERE booking_id = %s",
                  (booking_id,), commit=True)
    except Exception:
        current_app.logger.exception("Could not clear the technician")
    return jsonify({"message": "Rejection saved. No other suitable technician, assign manually."})
