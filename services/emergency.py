"""
services/emergency.py: "Need help now" emergency bookings.

  1. The customer sends an emergency request with GPS location and a service.
     The booking is created as Pending, with the emergency surcharge included.
  2. The nearest free technicians (up to ALERT_BATCH) receive an alert.
  3. The first technician to accept gets the job; the booking becomes Accepted.
  4. Alerts with no answer within ACCEPT_SECONDS expire, and the next nearest
     technicians are alerted. This repeats for up to MAX_ROUNDS rounds.

Technicians see alerts in Incoming requests. routes/technician.py calls
has_open_alert(), accept_emergency() and decline_emergency() on Accept and Reject.
"""
import math
from datetime import datetime, timedelta, timezone

from database.connection import run_query

IST = timezone(timedelta(hours=5, minutes=30))
ACCEPT_SECONDS = 120     # a technician has 2 minutes to answer an alert
ALERT_BATCH = 3          # technicians alerted per round
MAX_ROUNDS = 5           # after this, the request stays open for the admin
RECENT_MINUTES = 5       # a second tap within this time returns the same request

SERVICE_COLS = ("SELECT service_id, name, category, min_price, max_price, "
                "discount_pct, emergency_pct FROM services")


def _km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = p2 - p1
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def _notify(user_id, message):
    try:
        run_query("INSERT INTO notifications (user_id, message, type) VALUES (%s, %s, %s)",
                  (user_id, message, "emergency"), commit=True)
    except Exception:
        pass  # a failed notification must not block the alert itself


def _quote_row(s):
    off = float(s["discount_pct"] or 0)
    pct = int(s["emergency_pct"] or 0)
    low = float(s["min_price"]) * (100 - off) / 100
    high = float(s["max_price"]) * (100 - off) / 100
    return {
        "service_id": s["service_id"], "name": s["name"], "category": s["category"],
        "surcharge_pct": pct,
        "base_low": round(low), "base_high": round(high),
        "total_low": round(low * (100 + pct) / 100),
        "total_high": round(high * (100 + pct) / 100),
    }


def list_quotes():
    rows = run_query(SERVICE_COLS + " WHERE is_active = 1 ORDER BY name", fetch=True) or []
    return [_quote_row(s) for s in rows]


def quote(service_id):
    s = run_query(SERVICE_COLS + " WHERE service_id = %s AND is_active = 1",
                  (service_id,), fetch_one=True)
    return _quote_row(s) if s else None


def create_request(customer_id, service_id, lat, lng, address):
    recent = run_query(
        f"""SELECT r.booking_id FROM emergency_requests r
            JOIN bookings b ON b.booking_id = r.booking_id
            WHERE b.customer_id = %s AND b.status = 'Pending'
              AND r.created_at >= NOW() - INTERVAL {int(RECENT_MINUTES)} MINUTE
            ORDER BY r.booking_id DESC LIMIT 1""",
        (customer_id,), fetch_one=True)
    if recent:
        return {"booking_id": recent["booking_id"], "existing": True, "alerted": 0,
                "total_low": 0, "total_high": 0, "surcharge_pct": 0}

    q = quote(service_id)
    if not q:
        raise ValueError("Choose a valid service")

    now = datetime.now(IST)
    address = (address or "").strip()[:255] or f"{lat:.5f}, {lng:.5f}"
    run_query(
        """INSERT INTO bookings (customer_id, technician_id, service_id, location, booking_date,
                                 booking_time, service_cost, status, created_at)
           VALUES (%s, NULL, %s, %s, %s, %s, %s, 'Pending', NOW())""",
        (customer_id, service_id, address, now.date(), now.strftime("%H:%M:%S"), q["total_low"]),
        commit=True)
    booking = run_query(
        """SELECT booking_id FROM bookings WHERE customer_id = %s AND service_id = %s
           AND status = 'Pending' AND technician_id IS NULL
           ORDER BY booking_id DESC LIMIT 1""",
        (customer_id, service_id), fetch_one=True)
    booking_id = booking["booking_id"]

    run_query(
        """INSERT INTO emergency_requests (booking_id, latitude, longitude, address_text,
                                           surcharge_pct, alert_round, created_at)
           VALUES (%s, %s, %s, %s, %s, 0, NOW())""",
        (booking_id, lat, lng, address, q["surcharge_pct"]), commit=True)

    alerted = alert_next_round(booking_id)
    return {"booking_id": booking_id, "existing": False, "alerted": alerted,
            "total_low": q["total_low"], "total_high": q["total_high"],
            "surcharge_pct": q["surcharge_pct"]}


def _eligible(booking_id, lat, lng, category):
    """Technicians who can take an emergency right now, nearest first."""
    rows = run_query(
        """SELECT p.user_id AS technician_id, t.latitude, t.longitude
           FROM technician_profiles p
           LEFT JOIN technicians t ON t.technician_id = p.user_id
           WHERE p.verified = 'approved' AND p.online = 1
             AND p.last_seen >= NOW() - INTERVAL 3 MINUTE
             AND NOT EXISTS (SELECT 1 FROM technician_leaves l
                              WHERE l.technician_id = p.user_id
                                AND CURDATE() BETWEEN l.start_date AND l.end_date)
             AND NOT EXISTS (SELECT 1 FROM bookings b
                              WHERE b.technician_id = p.user_id
                                AND b.booking_date = CURDATE()
                                AND b.status IN ('Accepted', 'Scheduled', 'In Progress')
                                AND ABS(TIMESTAMPDIFF(MINUTE,
                                        TIMESTAMP(b.booking_date, b.booking_time), NOW())) < 60)
             AND NOT EXISTS (SELECT 1 FROM emergency_alerts a
                              WHERE a.booking_id = %s AND a.technician_id = p.user_id)
             AND (NOT EXISTS (SELECT 1 FROM technician_skills sk WHERE sk.technician_id = p.user_id)
                  OR EXISTS (SELECT 1 FROM technician_skills sk
                              WHERE sk.technician_id = p.user_id AND sk.skill_category = %s))""",
        (booking_id, category), fetch=True) or []
    for r in rows:
        r["km"] = _km(lat, lng, r["latitude"], r["longitude"])
    rows.sort(key=lambda r: (r["km"] is None, r["km"] or 0))
    return rows


def alert_next_round(booking_id):
    """Alerts the next batch of technicians. Returns how many were alerted."""
    req = run_query(
        """SELECT r.latitude, r.longitude, r.alert_round, b.status, b.technician_id,
                  s.category, s.name AS service
           FROM emergency_requests r
           JOIN bookings b ON b.booking_id = r.booking_id
           JOIN services s ON s.service_id = b.service_id
           WHERE r.booking_id = %s""",
        (booking_id,), fetch_one=True)
    if not req or req["status"] != "Pending" or req["technician_id"] or req["alert_round"] >= MAX_ROUNDS:
        return 0

    still_open = run_query(
        "SELECT COUNT(*) AS n FROM emergency_alerts WHERE booking_id = %s AND status = 'Sent'",
        (booking_id,), fetch_one=True)["n"]
    if still_open:
        return 0

    chosen = _eligible(booking_id, req["latitude"], req["longitude"], req["category"])[:ALERT_BATCH]
    for t in chosen:
        run_query(
            "INSERT INTO emergency_alerts (booking_id, technician_id, status, sent_at) "
            "VALUES (%s, %s, 'Sent', NOW())",
            (booking_id, t["technician_id"]), commit=True)
        _notify(t["technician_id"],
                f"EMERGENCY: {req['service']} needed. Accept within 2 minutes in Incoming requests.")
    if chosen:
        run_query("UPDATE emergency_requests SET alert_round = alert_round + 1, round_sent_at = NOW() "
                  "WHERE booking_id = %s", (booking_id,), commit=True)
    return len(chosen)


def expire_emergencies():
    """Closes alerts nobody answered in time, then alerts the next technicians."""
    run_query(
        f"""UPDATE emergency_alerts SET status = 'Expired', responded_at = NOW()
            WHERE status = 'Sent' AND sent_at < NOW() - INTERVAL {int(ACCEPT_SECONDS)} SECOND""",
        commit=True)
    waiting = run_query(
        f"""SELECT r.booking_id FROM emergency_requests r
            JOIN bookings b ON b.booking_id = r.booking_id
            WHERE b.status = 'Pending' AND b.technician_id IS NULL
              AND r.alert_round < {int(MAX_ROUNDS)}
              AND NOT EXISTS (SELECT 1 FROM emergency_alerts a
                               WHERE a.booking_id = r.booking_id AND a.status = 'Sent')""",
        fetch=True) or []
    for w in waiting:
        alert_next_round(w["booking_id"])


def has_open_alert(booking_id, tech_id):
    return run_query(
        """SELECT 1 AS x FROM emergency_alerts a
           JOIN bookings b ON b.booking_id = a.booking_id
           WHERE a.booking_id = %s AND a.technician_id = %s AND a.status = 'Sent'
             AND b.status = 'Pending' AND b.technician_id IS NULL""",
        (booking_id, tech_id), fetch_one=True) is not None


def accept_emergency(booking_id, tech_id):
    if not has_open_alert(booking_id, tech_id):
        return {"error": "This alert is no longer open."}

    run_query(
        """UPDATE bookings SET technician_id = %s, status = 'Accepted'
           WHERE booking_id = %s AND status = 'Pending' AND technician_id IS NULL""",
        (tech_id, booking_id), commit=True)
    winner = run_query("SELECT technician_id FROM bookings WHERE booking_id = %s",
                       (booking_id,), fetch_one=True)
    if not winner or winner["technician_id"] != tech_id:
        run_query("UPDATE emergency_alerts SET status = 'Taken', responded_at = NOW() "
                  "WHERE booking_id = %s AND technician_id = %s AND status = 'Sent'",
                  (booking_id, tech_id), commit=True)
        return {"error": "Another technician accepted this job first."}

    run_query("UPDATE emergency_alerts SET status = 'Accepted', responded_at = NOW() "
              "WHERE booking_id = %s AND technician_id = %s AND status = 'Sent'",
              (booking_id, tech_id), commit=True)
    run_query("UPDATE emergency_alerts SET status = 'Taken', responded_at = NOW() "
              "WHERE booking_id = %s AND status = 'Sent'", (booking_id,), commit=True)
    run_query(
        """INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at)
           VALUES (%s, 'Accepted', 'Emergency accepted by technician', %s, NOW())""",
        (booking_id, tech_id), commit=True)
    return {"message": "Emergency accepted. Head to the address now."}


def decline_emergency(booking_id, tech_id):
    if not has_open_alert(booking_id, tech_id):
        return {"error": "This alert is no longer open."}
    run_query("UPDATE emergency_alerts SET status = 'Declined', responded_at = NOW() "
              "WHERE booking_id = %s AND technician_id = %s AND status = 'Sent'",
              (booking_id, tech_id), commit=True)
    alert_next_round(booking_id)
    return {"message": "Declined. The request has been passed on."}


def get_open_alerts(tid):
    """Open emergency alerts for this technician, shaped like Incoming requests."""
    rows = run_query(
        """SELECT a.booking_id, b.booking_date, b.booking_time, b.service_cost,
                  s.name AS service, u.name AS customer, r.address_text
           FROM emergency_alerts a
           JOIN bookings b ON b.booking_id = a.booking_id
           JOIN services s ON s.service_id = b.service_id
           JOIN emergency_requests r ON r.booking_id = a.booking_id
           LEFT JOIN users u ON u.user_id = b.customer_id
           WHERE a.technician_id = %s AND a.status = 'Sent'
             AND b.status = 'Pending' AND b.technician_id IS NULL
           ORDER BY a.sent_at""",
        (tid,), fetch=True) or []
    return [{"id": r["booking_id"], "service": "EMERGENCY: " + r["service"],
             "customer": r["customer"] or "Customer", "area": r["address_text"] or "",
             "date": r["booking_date"].isoformat(), "time": str(r["booking_time"])[:5],
             "amount": float(r["service_cost"] or 0)} for r in rows]


def status_for(booking_id, customer_id):
    expire_emergencies()
    row = run_query(
        """SELECT b.booking_id, b.status, b.technician_id, b.service_cost,
                  s.name AS service, u.name AS technician_name, r.alert_round
           FROM bookings b
           JOIN emergency_requests r ON r.booking_id = b.booking_id
           JOIN services s ON s.service_id = b.service_id
           LEFT JOIN users u ON u.user_id = b.technician_id
           WHERE b.booking_id = %s AND b.customer_id = %s""",
        (booking_id, customer_id), fetch_one=True)
    if not row:
        return None

    if row["technician_id"]:
        message = f"{row['technician_name'] or 'A technician'} has accepted your request."
    elif row["alert_round"] >= MAX_ROUNDS:
        message = "No technician has accepted yet. Our team has been alerted and will reach you."
    else:
        message = "Looking for the nearest free technician..."

    return {"booking_id": row["booking_id"], "status": row["status"], "service": row["service"],
            "technician": row["technician_name"], "total": float(row["service_cost"] or 0),
            "round": row["alert_round"], "message": message}
