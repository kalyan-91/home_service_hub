"""
routes/technician.py — backend for the technician dashboard.

Already registered in app.py:
    from routes.technician import technician_bp
    app.register_blueprint(technician_bp)

Jobs come from the `bookings` table (the same table the booking wizard,
remote booking, admin assignment and OTP flow use):
  * Incoming requests  = bookings assigned to this technician with status 'Assigned'
  * Today's schedule   = status 'Accepted', 'Scheduled' or 'In Progress'
  * Job history        = status 'Completed'
  * Accept  -> Assigned  => Accepted
  * Reject  -> released, and offered to the next technician automatically
  * No response within the accept window -> released and offered to the next technician
  * Mark done -> only after the OTP start (In Progress) => Completed

Presence (online / offline):
  * technician_profiles.online     = what the technician chose (set to 1 automatically
                                     when they open the dashboard after logging in)
  * technician_profiles.last_seen  = refreshed every minute by the dashboard
  * A technician counts as ONLINE for customers only while online=1 AND
    last_seen is within the last 3 minutes, so closing the browser or losing
    connection makes them offline automatically.
"""
import os, re, uuid
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from functools import wraps

from flask import (Blueprint, Response, current_app, g, jsonify, redirect,
                   render_template, request, send_from_directory, session)
from werkzeug.utils import secure_filename

from database.connection import get_pool
from services.maintenance import create_reminder_after_service
from services.assignment import release_and_reassign, expire_stale_assignments
from routes.technician_verification import is_verified
from services.emergency import expire_emergencies, get_open_alerts, has_open_alert, accept_emergency, decline_emergency

SESSION_USER_KEY = "user_id"
SESSION_ROLE_KEY = "role"

COMMISSION_PCT = 15
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
DOC_TYPES = {"id": "ID proof", "address": "Address proof", "cert": "Certificate"}
ALLOWED = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
MAGIC = {"pdf": b"%PDF", "png": b"\x89PNG", "jpg": b"\xff\xd8", "jpeg": b"\xff\xd8"}
MAX_BYTES = 5 * 1024 * 1024

technician_bp = Blueprint("technician", __name__)


# ───────────────────────── db helpers ─────────────────────────
def get_db():
    """One pooled connection per request; returned to the pool in the teardown below."""
    conn = g.get("tech_db")
    if conn is None:
        conn = get_pool().get_connection()
        g.tech_db = conn
    return conn

@technician_bp.teardown_app_request
def _release_db(exc=None):
    conn = g.pop("tech_db", None)
    if conn is not None:
        try:
            conn.close()          # on a pooled connection this returns it to the pool
        except Exception:
            pass

def rows(sql, args=()):
    cur = get_db().cursor(dictionary=True)
    try:
        cur.execute(sql, args)
        return cur.fetchall()
    finally:
        cur.close()

def one(sql, args=()):
    r = rows(sql, args)
    return r[0] if r else None

def run(sql, args=()):
    """Execute a write. Returns (rowcount, lastrowid)."""
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.execute(sql, args)
        conn.commit()
        return cur.rowcount, cur.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()

def run_many(sql, seq):
    conn = get_db()
    cur = conn.cursor()
    try:
        cur.executemany(sql, seq)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


# ───────────────────────── misc helpers ─────────────────────────
def err(msg, code=400):
    return jsonify(error=msg), code

def upload_root():
    """Vercel's filesystem is read-only except /tmp (and /tmp is not persistent).
    Move uploads to object storage (Vercel Blob / S3 / Cloudinary) for real use."""
    cfg = current_app.config.get("UPLOAD_DIR")
    if cfg:
        return cfg
    if os.environ.get("VERCEL"):
        return "/tmp/technician_docs"
    return os.path.join(current_app.root_path, "uploads", "technician_docs")

def hhmm(v):
    if v is None:
        return ""
    if hasattr(v, "total_seconds"):            # mysql.connector returns TIME as timedelta
        s = int(v.total_seconds())
        return f"{s // 3600:02d}:{(s % 3600) // 60:02d}"
    return str(v)[:5]

def valid_time(s):
    try:
        return datetime.strptime(s, "%H:%M")
    except (TypeError, ValueError):
        return None

def technician_required(fn):
    @wraps(fn)
    def wrapper(*a, **k):
        uid = session.get(SESSION_USER_KEY)
        if not uid:
            return err("Please sign in", 401)
        if session.get(SESSION_ROLE_KEY) != "technician":
            return err("Technicians only", 403)
        if not is_verified(uid):
            return err("Your technician application is not verified yet", 403)
        return fn(uid, *a, **k)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    def wrapper(*a, **k):
        if not session.get(SESSION_USER_KEY):
            return err("Please sign in", 401)
        if session.get(SESSION_ROLE_KEY) != "admin":
            return err("Admins only", 403)
        return fn(*a, **k)
    return wrapper

def ensure_profile(tid):
    run("INSERT IGNORE INTO technician_profiles (user_id) VALUES (%s)", (tid,))
    return one("SELECT * FROM technician_profiles WHERE user_id=%s", (tid,))

def touch_last_seen(tid):
    """Mark the technician as active right now."""
    run("UPDATE technician_profiles SET last_seen=NOW() WHERE user_id=%s", (tid,))

def refresh_verified(tid):
    """Recompute technician_profiles.verified from the 3 document statuses."""
    st = {r["doc_type"]: r["status"] for r in
          rows("SELECT doc_type,status FROM technician_documents WHERE technician_id=%s", (tid,))}
    vals = [st.get(k) for k in DOC_TYPES]
    if all(v == "approved" for v in vals):
        v = "approved"
    elif "rejected" in vals:
        v = "rejected"
    elif "pending" in vals:
        v = "pending"
    else:
        v = "none"
    run("UPDATE technician_profiles SET verified=%s WHERE user_id=%s", (v, tid))
    return v

def net(amount):
    return (Decimal(amount) * (100 - COMMISSION_PCT) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)


# ───────────────────────── bookings (the source of truth for jobs) ─────────────────────────
BOOKING_JOB_SELECT = """
    SELECT b.booking_id AS id, b.status,
           b.booking_date AS scheduled_date, b.booking_time AS scheduled_time,
           b.location AS area, b.service_cost AS amount,
           s.name AS service, u.name AS customer_name,
           rv.rating AS rating, rv.review_text AS review
    FROM bookings b
    JOIN services s ON s.service_id = b.service_id
    LEFT JOIN users u ON u.user_id = b.customer_id
    LEFT JOIN reviews rv ON rv.booking_id = b.booking_id
"""

def set_booking_status(booking_id, status, actor_id, note):
    run("UPDATE bookings SET status=%s WHERE booking_id=%s", (status, booking_id))
    run("INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at) "
        "VALUES (%s, %s, %s, %s, NOW())", (booking_id, status, note, actor_id))


# ───────────────────────── state (one call feeds the whole page) ─────────────────────────
def build_state(tid):
    try:
        user = one("SELECT name FROM users WHERE user_id=%s", (tid,)) or {}
    except Exception:
        user = {}
    prof = ensure_profile(tid)

    hours = {d: {"on": d != "Sunday", "from": "09:00", "to": "18:00"} for d in DAYS}
    for r in rows("SELECT day_of_week,is_on,start_time,end_time FROM technician_hours WHERE technician_id=%s", (tid,)):
        hours[r["day_of_week"]] = {"on": bool(r["is_on"]), "from": hhmm(r["start_time"]), "to": hhmm(r["end_time"])}

    leaves = [{"id": r["id"], "from": r["start_date"].isoformat(), "to": r["end_date"].isoformat(), "why": r["reason"]}
              for r in rows("SELECT * FROM technician_leaves WHERE technician_id=%s AND end_date>=CURDATE() ORDER BY start_date", (tid,))]

    def job(r):
        return {"id": r["id"], "service": r["service"], "customer": r["customer_name"] or "Customer",
                "area": r["area"] or "", "date": r["scheduled_date"].isoformat(),
                "time": hhmm(r["scheduled_time"]), "amount": float(r["amount"] or 0)}

    requests_ = [job(r) for r in rows(
        BOOKING_JOB_SELECT + " WHERE b.technician_id=%s AND b.status='Assigned' "
        "ORDER BY b.booking_date, b.booking_time", (tid,))]

    schedule = [job(r) for r in rows(
        BOOKING_JOB_SELECT + " WHERE b.technician_id=%s AND b.status IN ('Accepted','Scheduled','In Progress') "
        "ORDER BY b.booking_date, b.booking_time", (tid,))]

    history = []
    for r in rows(BOOKING_JOB_SELECT + " WHERE b.technician_id=%s AND b.status='Completed' "
                  "ORDER BY b.booking_date DESC, b.booking_time DESC LIMIT 200", (tid,)):
        history.append({"id": r["id"], "service": r["service"], "customer": r["customer_name"] or "Customer",
                        "date": r["scheduled_date"].isoformat(), "amount": float(r["amount"] or 0),
                        "rating": r["rating"] or 0, "review": r["review"] or "", "paid": False})

    payouts = [{"id": r["id"], "date": r["created_at"].date().isoformat(), "amount": float(r["amount"]), "ref": r["reference"]}
               for r in rows("SELECT * FROM technician_payouts WHERE technician_id=%s ORDER BY created_at DESC LIMIT 100", (tid,))]

    docs = {k: {"label": v, "status": "none"} for k, v in DOC_TYPES.items()}
    for r in rows("SELECT * FROM technician_documents WHERE technician_id=%s", (tid,)):
        docs[r["doc_type"]].update(status=r["status"], file=r["original_name"], comment=r["admin_comment"] or "")

    acc = prof["bank_account"] or ""
    return {
        "name": user.get("name") or "Technician",
        "verified": prof["verified"], "online": bool(prof["online"]), "commission": COMMISSION_PCT,
        "hours": hours, "leaves": leaves, "requests": requests_, "schedule": schedule,
        "history": history, "payouts": payouts, "docs": docs,
        "bank": {"holder": prof["bank_holder"] or "", "upi": prof["upi_id"] or "",
                 "ifsc": prof["bank_ifsc"] or "", "acc_masked": ("•••• " + acc[-4:]) if acc else ""},
    }


# ───────────────────────── pages & API ─────────────────────────
@technician_bp.route("/technician/dashboard")
def dashboard_page():
    if not session.get(SESSION_USER_KEY):
        return redirect("/login")
    if session.get(SESSION_ROLE_KEY) != "technician":
        return redirect("/")
    if not is_verified(session.get(SESSION_USER_KEY)):
        return redirect("/technician/apply")
    return render_template("dashboards/technician_dashboard.html")


@technician_bp.get("/api/technician/state")
@technician_required
def api_state(tid):
    ensure_profile(tid)
    touch_last_seen(tid)            # loading the dashboard counts as being active
    try:
        expire_stale_assignments()  # move jobs nobody answered to the next technician
    except Exception:
        current_app.logger.exception("Could not expire stale assignments")
    state = build_state(tid)
    try:
        expire_emergencies()                                    # time out old alerts first
        state["requests"] = get_open_alerts(tid) + state["requests"]
    except Exception:
        current_app.logger.exception("Could not load emergency alerts")
    return jsonify(state)

'''@technician_bp.get("/api/technician/state")
@technician_required
def api_state(tid):
    ensure_profile(tid)
    touch_last_seen(tid)            # loading the dashboard counts as being active
    try:
        expire_stale_assignments()  # move jobs nobody answered to the next technician
    except Exception:
        current_app.logger.exception("Could not expire stale assignments")
    return jsonify(build_state(tid))'''

# ---- presence (online / offline)
@technician_bp.post("/api/technician/online")
@technician_required
def api_online(tid):
    data = request.get_json(silent=True) or {}
    ensure_profile(tid)
    run("UPDATE technician_profiles SET online=%s, last_seen=NOW() WHERE user_id=%s",
        (1 if data.get("online") else 0, tid))
    return jsonify(ok=True)

@technician_bp.post("/api/technician/heartbeat")
@technician_required
def api_heartbeat(tid):
    """Called by the dashboard every minute while it is open."""
    ensure_profile(tid)
    touch_last_seen(tid)
    return jsonify(ok=True)

@technician_bp.post("/api/technician/offline")
@technician_required
def api_offline(tid):
    """Called on sign out."""
    run("UPDATE technician_profiles SET online=0 WHERE user_id=%s", (tid,))
    return jsonify(ok=True)

@technician_bp.put("/api/technician/hours")
@technician_required
def api_hours(tid):
    hours = (request.get_json(silent=True) or {}).get("hours")
    if not isinstance(hours, dict):
        return err("Invalid hours")
    clean = []
    for d in DAYS:
        h = hours.get(d)
        if not isinstance(h, dict):
            return err(f"Missing {d}")
        f, t = valid_time(h.get("from")), valid_time(h.get("to"))
        if not f or not t:
            return err(f"{d}: invalid time")
        on = bool(h.get("on"))
        if on and f >= t:
            return err(f"{d}: end time must be after start time")
        clean.append((tid, d, 1 if on else 0, f.strftime("%H:%M:%S"), t.strftime("%H:%M:%S")))
    run_many("INSERT INTO technician_hours (technician_id,day_of_week,is_on,start_time,end_time) VALUES (%s,%s,%s,%s,%s) "
             "ON DUPLICATE KEY UPDATE is_on=VALUES(is_on),start_time=VALUES(start_time),end_time=VALUES(end_time)", clean)
    return jsonify(ok=True)

@technician_bp.post("/api/technician/leaves")
@technician_required
def api_leave_add(tid):
    d = request.get_json(silent=True) or {}
    try:
        f, t = date.fromisoformat(d.get("from", "")), date.fromisoformat(d.get("to") or d.get("from", ""))
    except ValueError:
        return err("Invalid date")
    if t < f:
        return err("End date is before start date")
    if f < date.today():
        return err("You can only block today or future dates")
    why = (d.get("why") or "Leave").strip()[:200]
    run("INSERT INTO technician_leaves (technician_id,start_date,end_date,reason) VALUES (%s,%s,%s,%s)", (tid, f, t, why))
    return jsonify(ok=True), 201

@technician_bp.delete("/api/technician/leaves/<int:leave_id>")
@technician_required
def api_leave_del(tid, leave_id):
    n, _ = run("DELETE FROM technician_leaves WHERE id=%s AND technician_id=%s", (leave_id, tid))
    return jsonify(ok=True) if n else err("Not found", 404)

# ---- requests / schedule / history (driven by bookings)
@technician_bp.post("/api/technician/jobs/<int:job_id>/<action>")
@technician_required
def api_job_action(tid, job_id, action):
    '''if action not in ("accept", "reject", "complete"):
        return err("Unknown action", 404)'''
    if action in ("accept", "reject") and has_open_alert(job_id, tid):
        result = accept_emergency(job_id, tid) if action == "accept" else decline_emergency(job_id, tid)
        if "error" in result:
            return err(result["error"], 409)
        return jsonify(ok=True, message=result.get("message", ""))

    b = one("SELECT booking_id, status, booking_date, service_id, customer_id FROM bookings "
            "WHERE booking_id=%s AND technician_id=%s", (job_id, tid))
    if not b:
        return err("Job not found", 404)
    current = b["status"]

    if action == "accept":
        if current != "Assigned":
            return err(f"This job is '{current}', so it can't be accepted", 409)
        if one("SELECT 1 AS x FROM technician_leaves WHERE technician_id=%s AND %s BETWEEN start_date AND end_date",
               (tid, b["booking_date"])):
            return err("That date is blocked in your leave list", 409)
        set_booking_status(job_id, "Accepted", tid, "Accepted by technician")

    elif action == "reject":
        if current != "Assigned":
            return err(f"This job is '{current}', so it can't be rejected", 409)
        # Release the job and offer it to the next technician automatically.
        new_tech = release_and_reassign(job_id, tid, "Rejected by technician; reassigning")
        return jsonify(ok=True, reassigned=bool(new_tech))

    else:  # complete
        if current != "In Progress":
            return err("Start the job with the customer OTP before marking it done", 409)
        set_booking_status(job_id, "Completed", tid, "Job completed by technician")
        detail = one(
            """SELECT s.name AS service_name, b.service_cost, sr.appliance_id
               FROM bookings b
               JOIN services s ON s.service_id = b.service_id
               LEFT JOIN service_requests sr ON sr.request_id = b.request_id
               WHERE b.booking_id = %s""", (job_id,)) or {}
        run("INSERT INTO service_history (booking_id, appliance_id, service_type, cost, completed_date) "
            "VALUES (%s, %s, %s, %s, NOW())",
            (job_id, detail.get("appliance_id"), detail.get("service_name"), detail.get("service_cost")))
        try:
            create_reminder_after_service(job_id)
        except Exception:
            current_app.logger.exception("Could not create maintenance reminder for booking %s", job_id)

    return jsonify(ok=True)

# ---- verification & documents (feature 12)
@technician_bp.post("/api/technician/documents")
@technician_required
def api_doc_upload(tid):
    doc_type, f = request.form.get("doc_type"), request.files.get("file")
    if doc_type not in DOC_TYPES or not f or not f.filename:
        return err("Choose a document type and file")
    safe = secure_filename(f.filename)
    ext = safe.rsplit(".", 1)[-1].lower() if "." in safe else ""
    if ext not in ALLOWED or f.mimetype != ALLOWED[ext]:
        return err("Only PDF, JPG or PNG files allowed")
    head = f.stream.read(8); f.stream.seek(0, os.SEEK_END); size = f.stream.tell(); f.stream.seek(0)
    if size > MAX_BYTES:
        return err("File is larger than 5 MB", 413)
    if not head.startswith(MAGIC[ext]):
        return err("File content does not match its type")
    cur = one("SELECT status,stored_name FROM technician_documents WHERE technician_id=%s AND doc_type=%s", (tid, doc_type))
    if cur and cur["status"] == "approved":
        return err("This document is already approved", 409)

    folder = os.path.join(upload_root(), str(tid))
    os.makedirs(folder, exist_ok=True)
    stored = f"{doc_type}_{uuid.uuid4().hex}.{ext}"
    f.save(os.path.join(folder, stored))
    if cur:
        try: os.remove(os.path.join(folder, cur["stored_name"]))
        except OSError: pass
    ensure_profile(tid)
    run("INSERT INTO technician_documents (technician_id,doc_type,original_name,stored_name,status) VALUES (%s,%s,%s,%s,'pending') "
        "ON DUPLICATE KEY UPDATE original_name=VALUES(original_name),stored_name=VALUES(stored_name),"
        "status='pending',admin_comment=NULL,reviewed_at=NULL,uploaded_at=NOW()", (tid, doc_type, safe, stored))
    refresh_verified(tid)
    return jsonify(ok=True), 201

# ---- earnings & payouts (feature 13)
@technician_bp.put("/api/technician/bank")
@technician_required
def api_bank(tid):
    d = request.get_json(silent=True) or {}
    holder, upi = (d.get("holder") or "").strip(), (d.get("upi") or "").strip()
    acc, ifsc = (d.get("acc") or "").strip(), (d.get("ifsc") or "").strip().upper()
    if not holder or len(holder) > 100:
        return err("Account holder name is required")
    if upi and not re.fullmatch(r"[\w.\-]{2,}@[A-Za-z]{2,}", upi):
        return err("Invalid UPI ID")
    if acc and not re.fullmatch(r"\d{9,18}", acc):
        return err("Account number must be 9–18 digits")
    if ifsc and not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", ifsc):
        return err("Invalid IFSC code")
    prof = ensure_profile(tid)
    if not upi and not acc and not prof["bank_account"]:
        return err("Enter a UPI ID or bank account")
    run("UPDATE technician_profiles SET bank_holder=%s, upi_id=%s, bank_account=COALESCE(NULLIF(%s,''),bank_account), "
        "bank_ifsc=%s WHERE user_id=%s", (holder, upi or None, acc, ifsc or None, tid))
    return jsonify(ok=True)

@technician_bp.get("/api/technician/payouts/<int:pid>/statement")
@technician_required
def api_statement(tid, pid):
    p = one("SELECT * FROM technician_payouts WHERE id=%s AND technician_id=%s", (pid, tid))
    if not p:
        return err("Not found", 404)
    lines = ["HomeService OS - Payout statement", f"Reference: {p['reference']}",
             f"Date: {p['created_at']:%Y-%m-%d}", f"Net amount: Rs {p['amount']}",
             f"Commission rate: {COMMISSION_PCT}%", "", "Jobs included:"]
    for j in rows("SELECT service,scheduled_date,amount FROM technician_jobs WHERE payout_id=%s", (pid,)):
        lines.append(f"  {j['scheduled_date']}  {j['service']}  gross Rs {j['amount']}  net Rs {net(j['amount'])}")
    return Response("\n".join(lines), mimetype="text/plain",
                    headers={"Content-Disposition": f"attachment; filename=payout-{p['reference']}.txt"})


# ───────────────────────── admin side ─────────────────────────
@technician_bp.get("/admin/technician-documents/<int:tech_id>/<doc_type>/file")
@admin_required
def admin_doc_file(tech_id, doc_type):
    d = one("SELECT stored_name FROM technician_documents WHERE technician_id=%s AND doc_type=%s", (tech_id, doc_type))
    if not d:
        return err("Not found", 404)
    folder = os.path.abspath(os.path.join(upload_root(), str(tech_id)))
    return send_from_directory(folder, d["stored_name"])

@technician_bp.post("/api/admin/technician-documents/<int:tech_id>/<doc_type>/review")
@admin_required
def admin_review(tech_id, doc_type):
    d = request.get_json(silent=True) or {}
    status, comment = d.get("status"), (d.get("comment") or "").strip()[:300]
    if doc_type not in DOC_TYPES or status not in ("approved", "rejected"):
        return err("Invalid request")
    if status == "rejected" and not comment:
        return err("Add a comment when rejecting")
    n, _ = run("UPDATE technician_documents SET status=%s, admin_comment=%s, reviewed_at=NOW() "
               "WHERE technician_id=%s AND doc_type=%s", (status, comment or None, tech_id, doc_type))
    if not n:
        return err("Document not found", 404)
    return jsonify(ok=True, verified=refresh_verified(tech_id))

@technician_bp.post("/api/admin/technicians/<int:tech_id>/payouts")
@admin_required
def admin_create_payout(tech_id):
    """Pays out all completed, unpaid jobs (net of commission) in one transaction.
    NOTE: still reads technician_jobs; switch to bookings when payouts are built."""
    ref = ((request.get_json(silent=True) or {}).get("reference") or "").strip()[:60] or "PAY-" + uuid.uuid4().hex[:8].upper()
    conn = get_db(); cur = conn.cursor(dictionary=True)
    try:
        cur.execute("SELECT id,amount FROM technician_jobs WHERE technician_id=%s AND status='completed' AND paid=0 FOR UPDATE", (tech_id,))
        jobs = cur.fetchall()
        if not jobs:
            conn.rollback(); return err("Nothing to pay out")
        total = sum(net(j["amount"]) for j in jobs)
        cur.execute("INSERT INTO technician_payouts (technician_id,amount,reference) VALUES (%s,%s,%s)", (tech_id, total, ref))
        pid = cur.lastrowid
        ids = [j["id"] for j in jobs]
        cur.execute(f"UPDATE technician_jobs SET paid=1, payout_id=%s WHERE id IN ({','.join(['%s']*len(ids))})", [pid] + ids)
        conn.commit()
        return jsonify(ok=True, payout_id=pid, amount=float(total), jobs=len(ids)), 201
    except Exception:
        conn.rollback(); raise
    finally:
        cur.close()


# ───────────────────────── for your assignment logic ─────────────────────────
def available_technician_ids(when: datetime):
    """Online (seen in the last 3 minutes) + verified + inside working hours + not on leave.
    Automatic assignment now lives in services/assignment.py."""
    return [r["user_id"] for r in rows(
        """SELECT p.user_id FROM technician_profiles p
           JOIN technician_hours h ON h.technician_id=p.user_id AND h.day_of_week=%s AND h.is_on=1
                AND %s BETWEEN h.start_time AND h.end_time
           WHERE p.online=1 AND p.last_seen >= NOW() - INTERVAL 3 MINUTE AND p.verified='approved'
             AND NOT EXISTS (SELECT 1 FROM technician_leaves l WHERE l.technician_id=p.user_id
                             AND %s BETWEEN l.start_date AND l.end_date)""",
        (DAYS[when.weekday()], when.strftime("%H:%M:%S"), when.date()))]
