"""
routes/technician_verification.py
Technician Verification & Skill Assessment for HomeService OS.

Flow: apply -> admin checks documents -> interview scheduled -> assessment
      -> Selected -> admin marks Verified -> PDF letter emailed -> dashboard unlocked.

Uses: your database.connection.get_pool(), session["user_id"], session["role"],
      and your existing SMTP settings (see send_mail below).
"""
import io
import os
import re
import smtplib
from datetime import date, datetime
from email.message import EmailMessage
from functools import wraps

from flask import (Blueprint, Response, current_app, g, jsonify, redirect,
                   render_template, request, session)
from werkzeug.utils import secure_filename

from database.connection import get_pool

verification_bp = Blueprint("verification", __name__)

SESSION_USER_KEY = "user_id"
SESSION_ROLE_KEY = "role"

PASS_SCORE = 6          # average of the 3 scores needed for a category to pass
MAX_FILE = 1024 * 1024  # 1 MB per file (Vercel limits a whole request to ~4.5 MB)
ALLOWED = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png"}
MAGIC = {"pdf": b"%PDF", "png": b"\x89PNG", "jpg": b"\xff\xd8", "jpeg": b"\xff\xd8"}
DOC_FIELDS = {"id_proof": "id", "address_proof": "address", "certificate": "certificate"}
STATUSES = ["pending", "docs_approved", "interview_scheduled", "selected", "verified", "rejected"]

# Skill checklist the admin sees for each service category
CATEGORIES = {
    "Electrician": ["Wiring, MCB and switchboard safety", "Fault finding: short circuit, earthing, overload",
                    "Fan, light and appliance connections", "Use of tester, multimeter and tools"],
    "Plumber": ["Pipe fitting and leak repair", "Tap, flush tank and bathroom fittings",
                "Drain blockage and water pressure problems", "Use of pipe tools and sealants"],
    "AC Technician": ["Split and window AC servicing", "Gas leak check and refilling",
                      "Cooling problems and compressor basics", "Installation and electrical safety"],
    "Carpenter": ["Measuring, cutting and joinery", "Door, window and hinge repair",
                  "Furniture assembly and polishing", "Use of power tools and safety"],
    "Painter": ["Surface preparation and putty", "Colour mixing and finishing",
                "Interior and exterior paint types", "Ladder safety and clean-up"],
    "Appliance Repair": ["Washing machine and fridge faults", "Microwave, mixer and geyser basics",
                         "Using a multimeter to find faults", "Customer handling and safety"],
}


# ───────────────────────── database helpers ─────────────────────────
def get_db():
    conn = g.get("ver_db")
    if conn is None:
        conn = get_pool().get_connection()
        g.ver_db = conn
    return conn

@verification_bp.teardown_app_request
def _release_db(exc=None):
    conn = g.pop("ver_db", None)
    if conn is not None:
        try:
            conn.close()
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


# ───────────────────────── small helpers ─────────────────────────
def err(msg, code=400):
    return jsonify(error=msg), code

def hhmm(v):
    if v is None:
        return ""
    if hasattr(v, "total_seconds"):
        s = int(v.total_seconds())
        return f"{s // 3600:02d}:{(s % 3600) // 60:02d}"
    return str(v)[:5]

def tech_required(fn):
    @wraps(fn)
    def wrapper(*a, **k):
        uid = session.get(SESSION_USER_KEY)
        if not uid:
            return err("Please sign in", 401)
        if session.get(SESSION_ROLE_KEY) != "technician":
            return err("Technicians only", 403)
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

def is_verified(uid):
    """Used by routes/technician.py to lock the dashboard until the technician is verified."""
    r = one("SELECT status FROM technician_applications WHERE user_id=%s", (uid,))
    return bool(r and r["status"] == "verified")

def get_app(aid):
    return one("SELECT * FROM technician_applications WHERE id=%s", (aid,))

def cats_of(a):
    return [c for c in (a["categories"] or "").split(",") if c]

def ser_app(a):
    out = dict(a)
    for k in ("applied_at", "updated_at", "verified_at"):
        out[k] = str(a[k])[:16] if a.get(k) else None
    out["categories"] = cats_of(a)
    out["approved_categories"] = [c for c in (a.get("approved_categories") or "").split(",") if c.strip()]
    return out

def ser_interview(i):
    return {"id": i["id"], "date": i["interview_date"].isoformat(), "time": hhmm(i["interview_time"]),
            "mode": i["mode"], "location": i["location"], "status": i["status"]}

def active_interview(aid):
    i = one("SELECT * FROM technician_interviews WHERE application_id=%s AND status='scheduled' "
            "ORDER BY id DESC LIMIT 1", (aid,))
    return ser_interview(i) if i else None

def pretty_interview(i):
    d = datetime.strptime(i["date"], "%Y-%m-%d").strftime("%A, %d %B %Y")
    t = datetime.strptime(i["time"], "%H:%M").strftime("%I:%M %p")
    where = "Meeting link" if i["mode"] == "online" else "Location"
    return f"Date: {d}\nTime: {t}\nMode: {i['mode'].title()}\n{where}: {i['location']}"

def passed_categories(aid):
    out = []
    for r in rows("SELECT category,knowledge,practical,safety FROM technician_assessments WHERE application_id=%s", (aid,)):
        if (r["knowledge"] + r["practical"] + r["safety"]) / 3 >= PASS_SCORE:
            out.append(r["category"])
    return out


# ───────────────────────── email (SMTP) ─────────────────────────
def _cfg(*names, default=None):
    for n in names:
        v = current_app.config.get(n) or os.environ.get(n)
        if v:
            return v
    return default

def send_mail(to, subject, body, attachment=None):
    """Send one email. attachment = (filename, pdf_bytes). Returns True/False, never raises.
    Reads your existing SMTP settings. If your config.py uses different names, add them below."""
    host = _cfg("MAIL_SERVER", "SMTP_HOST", "SMTP_SERVER", "EMAIL_HOST")
    user = _cfg("MAIL_USERNAME", "SMTP_USER", "SMTP_USERNAME", "EMAIL_HOST_USER", "EMAIL_USER")
    pwd = _cfg("MAIL_PASSWORD", "SMTP_PASSWORD", "EMAIL_HOST_PASSWORD", "EMAIL_PASS")
    port = int(_cfg("MAIL_PORT", "SMTP_PORT", "EMAIL_PORT", default=587))
    sender = _cfg("MAIL_DEFAULT_SENDER", "MAIL_FROM", "SMTP_FROM", default=user)
    if isinstance(sender, (tuple, list)):
        sender = sender[-1]
    if not (host and user and pwd and to):
        current_app.logger.warning("Email not sent: SMTP settings or recipient missing")
        return False
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, to
    msg.set_content(body + "\n\nRegards,\nHomeService OS Team")
    if attachment:
        msg.add_attachment(attachment[1], maintype="application", subtype="pdf", filename=attachment[0])
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            server.starttls()
        with server:
            server.login(user, pwd)
            server.send_message(msg)
        return True
    except Exception as e:
        current_app.logger.error("Email failed: %s", e)
        return False


# ───────────────────────── PDF letter ─────────────────────────
def build_letter(a):
    from reportlab.lib.colors import HexColor
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import simpleSplit
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    W, H = A4
    navy, orange, ink = HexColor("#1b2a3d"), HexColor("#f26b21"), HexColor("#1f2937")

    c.setFillColor(navy); c.rect(0, H - 100, W, 100, stroke=0, fill=1)
    c.setFillColor(orange); c.rect(0, H - 104, W, 4, stroke=0, fill=1)
    c.setFillColor(HexColor("#ffffff")); c.setFont("Helvetica-Bold", 24); c.drawString(50, H - 55, "HomeService OS")
    c.setFillColor(HexColor("#b8c4d4")); c.setFont("Helvetica", 10); c.drawString(50, H - 76, "Better Services, Happier Homes")

    c.setFillColor(navy); c.setFont("Helvetica-Bold", 17)
    c.drawCentredString(W / 2, H - 160, "TECHNICIAN VERIFICATION LETTER")
    c.setStrokeColor(orange); c.setLineWidth(2); c.line(W / 2 - 90, H - 168, W / 2 + 90, H - 168)

    y = H - 215
    c.setFillColor(ink); c.setFont("Helvetica", 11)
    c.drawString(60, y, f"Date of issue: {date.today().strftime('%d %B %Y')}")
    y -= 30
    c.setFont("Helvetica-Bold", 12); c.drawString(60, y, f"Dear {a['full_name']},")
    y -= 24
    intro = ("We are pleased to inform you that you have successfully completed the document verification, "
             "interview and skill assessment of HomeService OS. You are now a verified technician on our platform.")
    c.setFont("Helvetica", 11)
    for line in simpleSplit(intro, "Helvetica", 11, W - 120):
        c.drawString(60, y, line); y -= 16

    y -= 14
    details = [("Technician name", a["full_name"]), ("Technician ID", a["technician_code"]),
               ("Approved service categories", (a["approved_categories"] or "").replace(",", ", ")),
               ("Verification status", "VERIFIED"),
               ("Date of verification", (a["verified_at"] or datetime.now()).strftime("%d %B %Y"))]
    c.setFillColor(HexColor("#f4f6fa")); c.roundRect(50, y - 20 - len(details) * 30, W - 100, 30 + len(details) * 30, 8, stroke=0, fill=1)
    y -= 12
    for k, v in details:
        c.setFillColor(HexColor("#5b6470")); c.setFont("Helvetica", 10); c.drawString(65, y, k)
        c.setFillColor(ink); c.setFont("Helvetica-Bold", 11)
        lines = simpleSplit(str(v), "Helvetica-Bold", 11, 270) or [""]
        for ln in lines:
            c.drawString(250, y, ln); y -= 14
        y -= 12 if len(lines) == 1 else 6

    y -= 36
    closing = ("You can now sign in with your registered account and open the technician dashboard to manage "
               "your profile, availability, customer bookings, services and earnings. Please follow the platform "
               "safety guidelines and treat every customer with respect.")
    c.setFillColor(ink); c.setFont("Helvetica", 11)
    for line in simpleSplit(closing, "Helvetica", 11, W - 120):
        c.drawString(60, y, line); y -= 16

    y -= 40
    c.setFont("Helvetica-Bold", 11); c.drawString(60, y, "Authorised Signatory")
    c.setFont("Helvetica", 10); c.setFillColor(HexColor("#5b6470"))
    c.drawString(60, y - 15, "Admin, HomeService OS")

    c.setStrokeColor(HexColor("#e5e7eb")); c.setLineWidth(1); c.line(50, 70, W - 50, 70)
    c.setFont("Helvetica", 9)
    c.drawCentredString(W / 2, 54, "HomeService OS  |  home-service-hub-silk.vercel.app  |  This is a computer-generated letter.")
    c.showPage(); c.save()
    return buf.getvalue()


# ───────────────────────── technician side ─────────────────────────
@verification_bp.route("/technician/apply")
def apply_page():
    if not session.get(SESSION_USER_KEY):
        return redirect("/login")
    if session.get(SESSION_ROLE_KEY) != "technician":
        return redirect("/")
    return render_template("technician/apply.html")

@verification_bp.get("/api/verification/me")
@tech_required
def api_me(uid):
    a = one("SELECT * FROM technician_applications WHERE user_id=%s", (uid,))
    return jsonify(categories=list(CATEGORIES),
                   application=ser_app(a) if a else None,
                   interview=active_interview(a["id"]) if a else None)

def read_upload(f, label, required=True):
    if not f or not f.filename:
        if required:
            raise ValueError(f"{label} is required")
        return None
    safe = secure_filename(f.filename) or "document"
    ext = safe.rsplit(".", 1)[-1].lower() if "." in safe else ""
    if ext not in ALLOWED or f.mimetype != ALLOWED[ext]:
        raise ValueError(f"{label}: only PDF, JPG or PNG files are allowed")
    data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError(f"{label} is larger than 1 MB")
    if not data.startswith(MAGIC[ext]):
        raise ValueError(f"{label}: file content does not match its type")
    return safe, ALLOWED[ext], data

@verification_bp.post("/api/verification/apply")
@tech_required
def api_apply(uid):
    f = request.form
    name, email = f.get("full_name", "").strip(), f.get("email", "").strip()
    phone = re.sub(r"[\s-]", "", f.get("phone", ""))
    address, city = f.get("address", "").strip(), f.get("city", "").strip()
    pincode, about = f.get("pincode", "").strip(), f.get("about", "").strip()[:500]
    cats = [c for c in f.getlist("categories") if c in CATEGORIES]

    if not 2 <= len(name) <= 100:
        return err("Enter your full name")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 150:
        return err("Enter a valid email address")
    if not re.fullmatch(r"\+?\d{10,13}", phone):
        return err("Enter a valid phone number")
    if not 5 <= len(address) <= 255 or not city or len(city) > 80:
        return err("Enter your full address and city")
    if not re.fullmatch(r"\d{6}", pincode):
        return err("Pincode must be 6 digits")
    if not cats:
        return err("Select at least one service category")
    try:
        exp = int(f.get("experience_years", ""))
        if not 0 <= exp <= 60:
            raise ValueError
    except ValueError:
        return err("Enter your years of experience (0 to 60)")

    try:
        docs = {"id": read_upload(request.files.get("id_proof"), "ID proof"),
                "address": read_upload(request.files.get("address_proof"), "Address proof"),
                "certificate": read_upload(request.files.get("certificate"), "Certificate", required=False)}
    except ValueError as e:
        return err(str(e))

    existing = one("SELECT id,status FROM technician_applications WHERE user_id=%s", (uid,))
    if existing and existing["status"] != "rejected":
        return err("You have already applied", 409)
    if existing:                                    # re-apply after rejection: start fresh
        run("DELETE FROM technician_applications WHERE id=%s", (existing["id"],))

    _, aid = run("INSERT INTO technician_applications (user_id,full_name,email,phone,address,city,pincode,"
                 "categories,experience_years,about) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                 (uid, name, email, phone, address, city, pincode, ",".join(cats), exp, about or None))
    for dtype, item in docs.items():
        if item:
            run("INSERT INTO technician_app_docs (application_id,doc_type,filename,mime,data) VALUES (%s,%s,%s,%s,%s)",
                (aid, dtype, item[0], item[1], item[2]))

    send_mail(email, "HomeService OS: we received your technician application",
              f"Hello {name},\n\nThank you for applying as a technician on HomeService OS.\n"
              f"Categories applied: {', '.join(cats)}\n\n"
              "Our team will check your documents first. If they are approved, we will email you the interview "
              "details. You can follow your status any time after signing in.")
    return jsonify(ok=True), 201


# ───────────────────────── admin: pages & lists ─────────────────────────
@verification_bp.route("/admin/technician-verification")
def admin_page():
    if session.get(SESSION_ROLE_KEY) != "admin":
        return redirect("/admin/login")
    return render_template("admin/technician_verification.html")

@verification_bp.get("/api/admin/verification/applications")
@admin_required
def admin_list():
    st = request.args.get("status")
    sql = ("SELECT id,full_name,email,phone,city,categories,experience_years,status,applied_at "
           "FROM technician_applications")
    args = ()
    if st in STATUSES:
        sql += " WHERE status=%s"
        args = (st,)
    sql += " ORDER BY applied_at DESC LIMIT 300"
    apps = [ser_app(r) for r in rows(sql, args)]
    counts = {r["status"]: r["n"] for r in rows("SELECT status,COUNT(*) AS n FROM technician_applications GROUP BY status")}
    return jsonify(apps=apps, counts=counts)

@verification_bp.get("/api/admin/verification/applications/<int:aid>")
@admin_required
def admin_detail(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    docs = rows("SELECT id,doc_type,filename,LENGTH(data) AS size FROM technician_app_docs WHERE application_id=%s", (aid,))
    ints = [ser_interview(i) for i in rows("SELECT * FROM technician_interviews WHERE application_id=%s ORDER BY id DESC", (aid,))]
    ass = rows("SELECT category,knowledge,practical,safety,remarks FROM technician_assessments WHERE application_id=%s", (aid,))
    return jsonify(application=ser_app(a), docs=docs, interviews=ints, assessments=ass,
                   checklists={c: CATEGORIES[c] for c in cats_of(a) if c in CATEGORIES}, pass_score=PASS_SCORE)

@verification_bp.get("/admin/verification/docs/<int:doc_id>")
@admin_required
def admin_doc(doc_id):
    d = one("SELECT filename,mime,data FROM technician_app_docs WHERE id=%s", (doc_id,))
    if not d:
        return err("Not found", 404)
    return Response(d["data"], mimetype=d["mime"],
                    headers={"Content-Disposition": f'inline; filename="{d["filename"]}"'})


# ───────────────────────── admin: workflow steps ─────────────────────────
@verification_bp.post("/api/admin/verification/applications/<int:aid>/documents")
@admin_required
def admin_documents(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    if a["status"] != "pending":
        return err("Documents were already reviewed", 409)
    d = request.get_json(silent=True) or {}
    decision, reason = d.get("decision"), (d.get("reason") or "").strip()[:300]
    if decision == "approve":
        run("UPDATE technician_applications SET status='docs_approved', reject_reason=NULL WHERE id=%s", (aid,))
        return jsonify(ok=True)
    if decision == "reject":
        if not reason:
            return err("Enter a reason for rejecting")
        run("UPDATE technician_applications SET status='rejected', reject_reason=%s WHERE id=%s", (reason, aid))
        sent = send_mail(a["email"], "HomeService OS: update on your technician application",
                         f"Hello {a['full_name']},\n\nWe checked your documents and could not approve your application.\n"
                         f"Reason: {reason}\n\nYou can sign in and apply again with correct documents.")
        return jsonify(ok=True, email_sent=sent)
    return err("Invalid decision")

@verification_bp.post("/api/admin/verification/applications/<int:aid>/interview")
@admin_required
def admin_interview(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    if a["status"] not in ("docs_approved", "interview_scheduled"):
        return err("Approve the documents first", 409)
    d = request.get_json(silent=True) or {}
    try:
        day = date.fromisoformat(d.get("date", ""))
        tm = datetime.strptime(d.get("time", ""), "%H:%M")
    except ValueError:
        return err("Enter a valid date and time")
    if day < date.today():
        return err("Interview date cannot be in the past")
    mode, loc = d.get("mode"), (d.get("location") or "").strip()[:255]
    if mode not in ("online", "offline"):
        return err("Choose online or offline")
    if mode == "online" and not loc.lower().startswith(("http://", "https://")):
        return err("Enter the meeting link (starting with https://)")
    if mode == "offline" and len(loc) < 5:
        return err("Enter the interview location")

    reschedule = a["status"] == "interview_scheduled"
    if reschedule:
        run("UPDATE technician_interviews SET status='rescheduled' WHERE application_id=%s AND status='scheduled'", (aid,))
    run("INSERT INTO technician_interviews (application_id,interview_date,interview_time,mode,location) "
        "VALUES (%s,%s,%s,%s,%s)", (aid, day, tm.strftime("%H:%M:%S"), mode, loc))
    run("UPDATE technician_applications SET status='interview_scheduled' WHERE id=%s", (aid,))

    info = pretty_interview({"date": day.isoformat(), "time": tm.strftime("%H:%M"), "mode": mode, "location": loc})
    if reschedule:
        subject, intro = "HomeService OS: your interview has been rescheduled", "Your interview has been rescheduled. New details:"
    else:
        subject, intro = "HomeService OS: your interview is scheduled", "Your documents are approved. Your interview details are:"
    sent = send_mail(a["email"], subject, f"Hello {a['full_name']},\n\n{intro}\n\n{info}\n\n"
                     "Please keep your original documents ready. You will be asked about your skills in: "
                     f"{', '.join(cats_of(a))}.")
    return jsonify(ok=True, email_sent=sent)

@verification_bp.post("/api/admin/verification/applications/<int:aid>/interview/cancel")
@admin_required
def admin_interview_cancel(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    if a["status"] != "interview_scheduled":
        return err("No interview to cancel", 409)
    cur = active_interview(aid)
    run("UPDATE technician_interviews SET status='cancelled' WHERE application_id=%s AND status='scheduled'", (aid,))
    run("UPDATE technician_applications SET status='docs_approved' WHERE id=%s", (aid,))
    sent = send_mail(a["email"], "HomeService OS: your interview has been cancelled",
                     f"Hello {a['full_name']},\n\nYour interview has been cancelled.\n\n"
                     + (pretty_interview(cur) + "\n\n" if cur else "")
                     + "We will email you again when a new interview is scheduled.")
    return jsonify(ok=True, email_sent=sent)

@verification_bp.post("/api/admin/verification/applications/<int:aid>/assessment")
@admin_required
def admin_assessment(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    if a["status"] != "interview_scheduled":
        return err("Schedule the interview before recording the result", 409)
    d = request.get_json(silent=True) or {}
    result, remarks = d.get("result"), (d.get("remarks") or "").strip()[:500]
    if result not in ("selected", "rejected"):
        return err("Choose Selected or Rejected")
    valid_cats = cats_of(a)
    clean = []
    for s in d.get("scores") or []:
        cat = s.get("category")
        try:
            k, p, sf = int(s.get("knowledge")), int(s.get("practical")), int(s.get("safety"))
        except (TypeError, ValueError):
            return err(f"{cat}: enter all three scores")
        if cat not in valid_cats or not all(1 <= v <= 10 for v in (k, p, sf)):
            return err(f"{cat}: scores must be between 1 and 10")
        clean.append((aid, cat, k, p, sf, (s.get("remarks") or "").strip()[:500] or None))
    if result == "selected" and not any((k + p + sf) / 3 >= PASS_SCORE for _, _, k, p, sf, _ in clean):
        return err(f"Select only when at least one category has an average score of {PASS_SCORE} or more")
    if result == "rejected" and not remarks:
        return err("Enter the reason for rejecting")

    for row in clean:
        run("INSERT INTO technician_assessments (application_id,category,knowledge,practical,safety,remarks) "
            "VALUES (%s,%s,%s,%s,%s,%s) ON DUPLICATE KEY UPDATE knowledge=VALUES(knowledge),"
            "practical=VALUES(practical),safety=VALUES(safety),remarks=VALUES(remarks)", row)
    run("UPDATE technician_interviews SET status='completed' WHERE application_id=%s AND status='scheduled'", (aid,))
    run("UPDATE technician_applications SET status=%s, admin_remarks=%s, reject_reason=%s WHERE id=%s",
        (result, remarks or None, remarks if result == "rejected" else None, aid))

    if result == "selected":
        sent = send_mail(a["email"], "HomeService OS: you passed the interview",
                         f"Hello {a['full_name']},\n\nCongratulations! You passed the interview and skill assessment.\n"
                         "Our admin will complete your final verification shortly. You will receive your verification "
                         "letter and login instructions by email.")
    else:
        sent = send_mail(a["email"], "HomeService OS: interview result",
                         f"Hello {a['full_name']},\n\nThank you for attending the interview. Unfortunately we could not "
                         f"select you at this time.\nReason: {remarks}\n\nYou can improve your skills and apply again.")
    return jsonify(ok=True, email_sent=sent)

@verification_bp.post("/api/admin/verification/applications/<int:aid>/verify")
@admin_required
def admin_verify(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    if a["status"] != "selected":
        return err("Only selected technicians can be verified", 409)
    passed = passed_categories(aid)
    if not passed:
        return err("No category has a passing assessment", 409)
    code = f"HSOS-T-{aid:05d}"
    run("UPDATE technician_applications SET status='verified', technician_code=%s, approved_categories=%s, "
        "verified_at=NOW(), reject_reason=NULL WHERE id=%s", (code, ",".join(passed), aid))
    try:    # keep your existing technician matching in sync (ignored if that table/column differs)
        run("UPDATE technicians SET verification_status='verified' WHERE technician_id=%s", (a["user_id"],))
    except Exception:
        pass

    a = get_app(aid)
    pdf = build_letter(a)
    sent = send_mail(a["email"], "HomeService OS: you are a verified technician",
                     f"Hello {a['full_name']},\n\nYour verification is complete. Your Technician ID is {code}.\n"
                     f"Approved categories: {', '.join(passed)}.\n\n"
                     f"How to start:\n1. Open {request.host_url.rstrip('/')}/login\n"
                     "2. Sign in with your registered account\n3. Open your technician dashboard to set your "
                     "availability and receive bookings.\n\nYour verification letter is attached.",
                     attachment=(f"HomeService-OS-Verification-{code}.pdf", pdf))
    return jsonify(ok=True, technician_code=code, email_sent=sent)

@verification_bp.get("/api/admin/verification/applications/<int:aid>/letter")
@admin_required
def admin_letter(aid):
    a = get_app(aid)
    if not a:
        return err("Not found", 404)
    if a["status"] != "verified":
        return err("The letter is available after verification", 409)
    return Response(build_letter(a), mimetype="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="Verification-{a["technician_code"]}.pdf"'})
