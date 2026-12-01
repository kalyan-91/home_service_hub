from datetime import date, datetime
from functools import wraps

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session

from database.connection import run_query

admin_complaints_bp = Blueprint("admin_complaints", __name__)

STATUSES = ("Open", "In Review", "Resolved")


def tidy_status(value):
    """Show older status values as one of the three roadmap statuses."""
    s = str(value or "").lower().replace("_", " ").strip()
    if s in ("resolved", "closed"):
        return "Resolved"
    if s in ("in review", "in progress"):
        return "In Review"
    return "Open"


def when(value):
    return value.strftime("%d %b %Y, %H:%M") if hasattr(value, "strftime") else str(value or "")


def body():
    return request.get_json(silent=True) or {}


def fail(message, code=400):
    return jsonify({"error": message}), code


def admin_api(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            return fail("Admin access only", 403)
        try:
            return view(*args, **kwargs)
        except Exception as e:
            current_app.logger.exception("Complaint action failed")
            return fail(str(e), 500)
    return wrapper


def get_complaint(complaint_id):
    rows = run_query(
        "SELECT c.complaint_id, c.customer_id, c.booking_id, c.status, b.service_cost "
        "FROM complaints c LEFT JOIN bookings b ON b.booking_id = c.booking_id "
        "WHERE c.complaint_id = %s", (complaint_id,), fetch=True)
    return rows[0] if rows else None


def add_history(complaint_id, status, action, note, amount=None):
    run_query(
        "INSERT INTO complaint_history (complaint_id, status, action, note, refund_amount) "
        "VALUES (%s, %s, %s, %s, %s)", (complaint_id, status, action, note, amount))


def tell_customer(user_id, message):
    try:
        run_query("INSERT INTO notifications (user_id, message, type) VALUES (%s, %s, %s)",
                  (user_id, message, "system"))
    except Exception:
        current_app.logger.exception("Could not send the notification")


@admin_complaints_bp.route("/admin/complaints")
def complaints_page():
    if session.get("role") != "admin":
        return redirect("/admin/login")
    return render_template("admin/admin_complaints.html")


@admin_complaints_bp.route("/admin/api/complaint-desk")
@admin_api
def complaint_list():
    complaints = run_query(
        "SELECT c.complaint_id AS id, c.booking_id, c.subject, c.description, c.status, "
        "c.created_at, u.name AS customer, t.name AS technician, s.name AS service, "
        "b.service_cost FROM complaints c "
        "LEFT JOIN users u ON u.user_id = c.customer_id "
        "LEFT JOIN bookings b ON b.booking_id = c.booking_id "
        "LEFT JOIN users t ON t.user_id = b.technician_id "
        "LEFT JOIN service_requests r ON r.request_id = b.request_id "
        "LEFT JOIN services s ON s.service_id = COALESCE(b.service_id, r.service_id) "
        "ORDER BY c.created_at DESC, c.complaint_id DESC", fetch=True)
    history = run_query(
        "SELECT complaint_id, status, action, note, refund_amount, created_at "
        "FROM complaint_history ORDER BY history_id", fetch=True)
    bookings = run_query(
        "SELECT b.booking_id AS id, u.name AS customer, b.booking_date FROM bookings b "
        "LEFT JOIN users u ON u.user_id = b.customer_id ORDER BY b.booking_id DESC", fetch=True)

    for c in complaints:
        c["status"] = tidy_status(c["status"])
        c["created_at"] = when(c["created_at"])
        c["service_cost"] = float(c["service_cost"] or 0)
        c["history"] = []
        c["refunded"] = 0.0
        for h in history:
            if h["complaint_id"] == c["id"]:
                amount = float(h["refund_amount"] or 0)
                c["refunded"] += amount
                c["history"].append({
                    "status": h["status"], "action": h["action"], "note": h["note"],
                    "amount": amount, "at": when(h["created_at"])})
    for b in bookings:
        b["booking_date"] = str(b["booking_date"] or "")
    return jsonify({"complaints": complaints, "bookings": bookings})


@admin_complaints_bp.route("/admin/api/complaint-desk", methods=["POST"])
@admin_api
def complaint_create():
    data = body()
    subject = str(data.get("subject", "")).strip()[:150]
    description = str(data.get("description", "")).strip()[:1000]
    found = run_query("SELECT booking_id, customer_id FROM bookings WHERE booking_id = %s",
                      (data.get("booking_id"),), fetch=True)
    if not found or not subject or not description:
        return fail("Choose a booking and fill in the subject and description")
    run_query(
        "INSERT INTO complaints (customer_id, booking_id, subject, description, status) "
        "VALUES (%s, %s, %s, %s, %s)",
        (found[0]["customer_id"], found[0]["booking_id"], subject, description, "Open"))
    return jsonify({"message": "Complaint added"}), 201


@admin_complaints_bp.route("/admin/api/complaint-desk/<int:complaint_id>/update",
                           methods=["POST"])
@admin_api
def complaint_update(complaint_id):
    c = get_complaint(complaint_id)
    if not c:
        return fail("Complaint not found", 404)
    status = body().get("status")
    note = str(body().get("note", "")).strip()[:1000]
    if status not in STATUSES:
        return fail("Choose a valid status")
    changed = status != tidy_status(c["status"])
    if not changed and not note:
        return fail("Change the status or write a note")
    if changed and status == "Resolved" and not note:
        return fail("Write a note explaining how it was resolved")
    run_query("UPDATE complaints SET status = %s WHERE complaint_id = %s",
              (status, complaint_id))
    add_history(complaint_id, status, "Status changed" if changed else "Note", note)
    if changed:
        tell_customer(c["customer_id"], f"Complaint #{complaint_id} is now {status}")
    return jsonify({"message": "Complaint updated"})


@admin_complaints_bp.route("/admin/api/complaint-desk/<int:complaint_id>/refund",
                           methods=["POST"])
@admin_api
def complaint_refund(complaint_id):
    """Records a refund decision. It does not move any money."""
    c = get_complaint(complaint_id)
    if not c:
        return fail("Complaint not found", 404)
    if tidy_status(c["status"]) == "Resolved":
        return fail("Reopen the complaint first")
    try:
        amount = round(float(body().get("amount")), 2)
    except (TypeError, ValueError):
        return fail("Enter a refund amount")
    done = run_query(
        "SELECT COALESCE(SUM(h.refund_amount), 0) AS total FROM complaint_history h "
        "JOIN complaints c ON c.complaint_id = h.complaint_id WHERE c.booking_id = %s",
        (c["booking_id"],), fetch=True)
    left = float(c["service_cost"] or 0) - float(done[0]["total"] or 0)
    if not 0 < amount <= left:
        return fail(f"Refund must be more than 0 and at most ₹{max(left, 0):,.2f}")
    add_history(complaint_id, tidy_status(c["status"]), "Refund",
                str(body().get("note", "")).strip()[:1000], amount)
    tell_customer(c["customer_id"],
                  f"Refund of Rs {amount:,.2f} approved for complaint #{complaint_id}")
    return jsonify({"message": "Refund recorded. Pay the customer separately."})


@admin_complaints_bp.route("/admin/api/complaint-desk/<int:complaint_id>/reservice",
                           methods=["POST"])
@admin_api
def complaint_reservice(complaint_id):
    """Creates a free follow-up booking for the same job."""
    c = get_complaint(complaint_id)
    if not c:
        return fail("Complaint not found", 404)
    if tidy_status(c["status"]) == "Resolved":
        return fail("Reopen the complaint first")
    if run_query("SELECT history_id FROM complaint_history WHERE complaint_id = %s "
                 "AND action = %s", (complaint_id, "Re-service"), fetch=True):
        return fail("A re-service is already booked for this complaint")
    try:
        day = date.fromisoformat(str(body().get("date")))
        time = datetime.strptime(str(body().get("time")), "%H:%M").strftime("%H:%M:00")
    except ValueError:
        return fail("Choose the new date and time")
    if day < date.today():
        return fail("The date cannot be in the past")
    run_query(
        "INSERT INTO bookings (customer_id, technician_id, service_id, request_id, location, "
        "booking_date, booking_time, service_cost, status) "
        "SELECT customer_id, technician_id, service_id, request_id, location, %s, %s, 0, %s "
        "FROM bookings WHERE booking_id = %s",
        (day.isoformat(), time, "Pending", c["booking_id"]))
    add_history(complaint_id, tidy_status(c["status"]), "Re-service",
                f"Free visit booked for {day.strftime('%d %b %Y')} at {time[:5]}")
    tell_customer(c["customer_id"],
                  f"A free re-service is booked for complaint #{complaint_id}")
    return jsonify({"message": "Free re-service booking created"})
