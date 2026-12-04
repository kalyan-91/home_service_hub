import secrets

from flask import Blueprint, jsonify, render_template, request, session
from database.connection import run_query

job_otp_bp = Blueprint("job_otp", __name__)

# Jobs the technician can arrive at and start: anything accepted but not yet in progress.
ARRIVABLE_STATUSES = ("Confirmed", "Assigned", "Accepted", "Scheduled")
STARTABLE_STATUSES = ("Confirmed", "Assigned", "Accepted", "Scheduled")
# Jobs shown on the technician's OTP page.
LISTED_STATUSES = ("Confirmed", "Assigned", "Accepted", "Scheduled", "In Progress")


def _technician():
    if "user_id" not in session or session.get("role") != "technician":
        return None
    return session["user_id"]


def _customer():
    if "user_id" not in session or session.get("role") != "customer":
        return None
    return session["user_id"]


def _history(booking_id, status, note, user_id):
    run_query(
        """INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at)
           VALUES (%s, %s, %s, %s, NOW())""",
        (booking_id, status, note, user_id),
        commit=True
    )


# ---------------------------------------------------------------
# Pages
# ---------------------------------------------------------------

@job_otp_bp.route("/technician/jobs/start")
def technician_jobs_page():
    if not _technician():
        return jsonify({"error": "Please log in as a technician first"}), 401
    return render_template("technician/job_start.html")


@job_otp_bp.route("/customer/job-otp")
def customer_otp_page():
    if not _customer():
        return jsonify({"error": "Please log in as a customer first"}), 401
    return render_template("customer/job_otp.html")


# ---------------------------------------------------------------
# Technician API
# ---------------------------------------------------------------

@job_otp_bp.route("/technician/api/my-jobs")
def my_jobs():
    tech_id = _technician()
    if not tech_id:
        return jsonify({"error": "Please log in as a technician first"}), 401

    rows = run_query(
        """SELECT b.booking_id, b.booking_date, b.booking_time, b.status,
                  s.name AS service_name,
                  (o.booking_id IS NOT NULL AND o.verified_at IS NULL) AS otp_sent
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           LEFT JOIN job_otps o ON o.booking_id = b.booking_id
           WHERE b.technician_id = %s
             AND b.status IN ('Confirmed', 'Assigned', 'Accepted', 'Scheduled', 'In Progress')
           ORDER BY b.booking_date, b.booking_time""",
        (tech_id,), fetch=True
    ) or []

    result = []
    for r in rows:
        job = dict(r)
        job["booking_date"] = r["booking_date"].isoformat()
        job["booking_time"] = str(r["booking_time"])[:5]
        job["otp_sent"] = bool(r["otp_sent"])
        result.append(job)
    return jsonify(result)


@job_otp_bp.route("/technician/api/bookings/<int:booking_id>/arrive", methods=["POST"])
def mark_arrived(booking_id):
    """Technician has reached the customer's home. Generates a 4-digit OTP for the customer."""
    tech_id = _technician()
    if not tech_id:
        return jsonify({"error": "Please log in as a technician first"}), 401

    booking = run_query(
        "SELECT booking_id, status FROM bookings WHERE booking_id = %s AND technician_id = %s",
        (booking_id, tech_id), fetch_one=True
    )
    if not booking:
        return jsonify({"error": "Job not found"}), 404
    if booking["status"] not in ARRIVABLE_STATUSES:
        return jsonify({"error": "This job cannot be started right now"}), 400

    otp = f"{secrets.randbelow(10000):04d}"
    run_query(
        """INSERT INTO job_otps (booking_id, otp_code, created_at, verified_at)
           VALUES (%s, %s, NOW(), NULL)
           ON DUPLICATE KEY UPDATE otp_code = VALUES(otp_code), created_at = NOW(), verified_at = NULL""",
        (booking_id, otp),
        commit=True
    )
    return jsonify({"ok": True, "message": "OTP sent to the customer. Ask them for the code."})


@job_otp_bp.route("/technician/api/bookings/<int:booking_id>/start", methods=["POST"])
def start_job(booking_id):
    """Technician enters the customer's OTP. Only then does the job become In Progress."""
    tech_id = _technician()
    if not tech_id:
        return jsonify({"error": "Please log in as a technician first"}), 401

    data = request.get_json(silent=True) or {}
    entered = (data.get("otp") or "").strip()
    if not entered.isdigit() or len(entered) != 4:
        return jsonify({"error": "Enter the 4-digit OTP from the customer"}), 400

    booking = run_query(
        "SELECT booking_id, status FROM bookings WHERE booking_id = %s AND technician_id = %s",
        (booking_id, tech_id), fetch_one=True
    )
    if not booking:
        return jsonify({"error": "Job not found"}), 404
    if booking["status"] not in STARTABLE_STATUSES:
        return jsonify({"error": "This job cannot be started right now"}), 400

    otp_row = run_query(
        "SELECT otp_code FROM job_otps WHERE booking_id = %s AND verified_at IS NULL",
        (booking_id,), fetch_one=True
    )
    if not otp_row:
        return jsonify({"error": "Ask the customer to send the OTP first (tap 'I have arrived')"}), 400
    if not secrets.compare_digest(otp_row["otp_code"], entered):
        return jsonify({"error": "Wrong OTP. Please check with the customer."}), 400

    run_query("UPDATE job_otps SET verified_at = NOW() WHERE booking_id = %s", (booking_id,), commit=True)
    run_query("UPDATE bookings SET status = 'In Progress' WHERE booking_id = %s", (booking_id,), commit=True)
    _history(booking_id, "In Progress", "Job started after customer OTP verified", tech_id)
    return jsonify({"ok": True, "message": "Job started"})


@job_otp_bp.route("/technician/api/bookings/<int:booking_id>/complete", methods=["POST"])
def complete_job(booking_id):
    """Technician marks an In Progress job as finished."""
    tech_id = _technician()
    if not tech_id:
        return jsonify({"error": "Please log in as a technician first"}), 401

    booking = run_query(
        "SELECT booking_id, status FROM bookings WHERE booking_id = %s AND technician_id = %s",
        (booking_id, tech_id), fetch_one=True
    )
    if not booking:
        return jsonify({"error": "Job not found"}), 404
    if booking["status"] != "In Progress":
        return jsonify({"error": "Only a job that is In Progress can be completed"}), 400

    run_query("UPDATE bookings SET status = 'Completed' WHERE booking_id = %s", (booking_id,), commit=True)
    _history(booking_id, "Completed", "Job marked completed by technician", tech_id)
    return jsonify({"ok": True, "message": "Job completed"})


# ---------------------------------------------------------------
# Customer API
# ---------------------------------------------------------------

@job_otp_bp.route("/customer/api/job-otps")
def customer_job_otps():
    """Returns the OTP for each of the customer's jobs where the technician has arrived."""
    customer_id = _customer()
    if not customer_id:
        return jsonify({"error": "Please log in as a customer first"}), 401

    try:
        rows = run_query(
            """SELECT b.booking_id, s.name AS service_name, o.otp_code
               FROM job_otps o
               JOIN bookings b ON b.booking_id = o.booking_id
               JOIN services s ON s.service_id = b.service_id
               WHERE b.customer_id = %s AND o.verified_at IS NULL""",
            (customer_id,), fetch=True
        ) or []
        return jsonify(rows)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        return jsonify({"error": f"{type(exc).__name__}: {exc}"}), 500
