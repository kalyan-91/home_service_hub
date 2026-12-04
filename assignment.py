"""
services/assignment.py: automatic technician assignment for bookings.

Flow:
  1. A customer books, and auto_assign() picks the best available technician.
  2. The technician sees the request (status Assigned) and taps Accept or Reject.
  3. Reject, or no answer within ACCEPT_WINDOW_MIN minutes, calls release_and_reassign(),
     which moves the booking to the next best technician who has not released it before.
  4. The admin can still assign manually from the Assign Technicians page.

A technician is eligible when:
  * verified = 'approved' (admin approved their documents)
  * online, and seen in the last 3 minutes
  * working hours cover the booking time (default: Monday to Saturday, 09:00 to 18:00)
  * not on leave that day
  * has no other active job at the same date and time
  * has the matching skill, or has no skills listed at all (treated as all-round)

Ranking: distance (if the technician has a location), then rating, then fewest open jobs.
"""
import math
from datetime import timedelta, timezone

from database.connection import run_query

IST = timezone(timedelta(hours=5, minutes=30))
ACCEPT_WINDOW_MIN = 10
ACTIVE_STATUSES = ("Assigned", "Accepted", "Scheduled", "In Progress")
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------

def _minutes(value):
    """Turns a TIME value (timedelta, time, or 'HH:MM[:SS]' text) into minutes after midnight."""
    if value is None:
        return None
    if hasattr(value, "total_seconds"):
        return int(value.total_seconds() // 60)
    if hasattr(value, "hour"):
        return value.hour * 60 + value.minute
    parts = str(value).split(":")
    return int(parts[0]) * 60 + int(parts[1])


def _distance_km(lat1, lon1, lat2, lon2):
    if None in (lat1, lon1, lat2, lon2):
        return None
    radius = 6371
    p1, p2 = math.radians(float(lat1)), math.radians(float(lat2))
    dp = p2 - p1
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(a))


def _load_booking(booking_id):
    return run_query(
        """SELECT b.booking_id, b.status, b.technician_id, b.booking_date, b.booking_time,
                  s.category, rb.latitude, rb.longitude
           FROM bookings b
           JOIN services s ON s.service_id = b.service_id
           LEFT JOIN remote_bookings rb ON rb.booking_id = b.booking_id
           WHERE b.booking_id = %s""",
        (booking_id,), fetch_one=True
    )


def _works_at(tech_id, day_name, minute):
    row = run_query(
        """SELECT is_on, start_time, end_time FROM technician_hours
           WHERE technician_id = %s AND day_of_week = %s""",
        (tech_id, day_name), fetch_one=True
    )
    if row is None:
        # Same default the dashboard shows: Monday to Saturday, 09:00 to 18:00
        if day_name == "Sunday":
            return False
        start, end, on = 9 * 60, 18 * 60, True
    else:
        on = bool(row["is_on"])
        start, end = _minutes(row["start_time"]), _minutes(row["end_time"])
    return on and start <= minute < end


def _candidates(booking):
    """Verified, online, free technicians with the right skill. Hours are checked in Python."""
    return run_query(
        """SELECT p.user_id AS technician_id, u.name, t.latitude, t.longitude,
                  (SELECT AVG(rv.rating) FROM bookings bb
                     JOIN reviews rv ON rv.booking_id = bb.booking_id
                    WHERE bb.technician_id = p.user_id) AS avg_rating,
                  (SELECT COUNT(*) FROM bookings bb
                    WHERE bb.technician_id = p.user_id
                      AND bb.status IN ('Assigned', 'Accepted', 'Scheduled', 'In Progress')) AS open_jobs
           FROM technician_profiles p
           JOIN users u ON u.user_id = p.user_id
           LEFT JOIN technicians t ON t.technician_id = p.user_id
           WHERE p.verified = 'approved'
             AND p.online = 1
             AND p.last_seen >= NOW() - INTERVAL 3 MINUTE
             AND NOT EXISTS (SELECT 1 FROM technician_leaves l
                              WHERE l.technician_id = p.user_id
                                AND %s BETWEEN l.start_date AND l.end_date)
             AND (EXISTS (SELECT 1 FROM technician_skills sk
                           WHERE sk.technician_id = p.user_id AND sk.skill_category = %s)
                  OR NOT EXISTS (SELECT 1 FROM technician_skills sk
                                  WHERE sk.technician_id = p.user_id))
             AND NOT EXISTS (SELECT 1 FROM bookings bb
                              WHERE bb.technician_id = p.user_id
                                AND bb.booking_date = %s
                                AND bb.booking_time = %s
                                AND bb.status IN ('Assigned', 'Accepted', 'Scheduled', 'In Progress'))""",
        (booking["booking_date"], booking["category"], booking["booking_date"], booking["booking_time"]),
        fetch=True
    ) or []


def _released_by(booking_id):
    """Technicians who previously rejected this booking or timed out on it."""
    rows = run_query(
        """SELECT DISTINCT changed_by FROM booking_status_history
           WHERE booking_id = %s AND status = 'Pending' AND changed_by IS NOT NULL""",
        (booking_id,), fetch=True
    ) or []
    return {r["changed_by"] for r in rows}


def _rank(booking, candidates, released):
    minute = _minutes(booking["booking_time"])
    weekday = DAYS[booking["booking_date"].weekday()]
    eligible = []
    for c in candidates:
        if c["technician_id"] in released:
            continue
        if not _works_at(c["technician_id"], weekday, minute):
            continue
        c["distance"] = _distance_km(c["latitude"], c["longitude"],
                                     booking["latitude"], booking["longitude"])
        eligible.append(c)
    eligible.sort(key=lambda c: (
        c["distance"] if c["distance"] is not None else 9999,
        -(float(c["avg_rating"]) if c["avg_rating"] is not None else 0),
        c["open_jobs"] or 0,
    ))
    return eligible


def _set_assigned(booking_id, tech_id, note):
    run_query("UPDATE bookings SET technician_id = %s, status = 'Assigned' WHERE booking_id = %s",
              (tech_id, booking_id), commit=True)
    run_query(
        """INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at)
           VALUES (%s, 'Assigned', %s, %s, NOW())""",
        (booking_id, note, tech_id), commit=True
    )


# ---------------------------------------------------------------
# Public functions
# ---------------------------------------------------------------

def auto_assign(booking_id):
    """Assigns the best free technician to a Pending booking with no technician.
    Returns the technician's user_id, or None if nobody is free."""
    booking = _load_booking(booking_id)
    if not booking or booking["technician_id"] or booking["status"] != "Pending":
        return None
    ranked = _rank(booking, _candidates(booking), _released_by(booking_id))
    if not ranked:
        return None
    tech_id = ranked[0]["technician_id"]
    _set_assigned(booking_id, tech_id, "Auto-assigned to the nearest available technician")
    return tech_id


def release_and_reassign(booking_id, released_by, reason):
    """Technician rejects or times out: clear them, log it, and offer the job to the next technician."""
    run_query("UPDATE bookings SET technician_id = NULL, status = 'Pending' WHERE booking_id = %s",
              (booking_id,), commit=True)
    run_query(
        """INSERT INTO booking_status_history (booking_id, status, note, changed_by, created_at)
           VALUES (%s, 'Pending', %s, %s, NOW())""",
        (booking_id, reason, released_by), commit=True
    )
    return auto_assign(booking_id)


def expire_stale_assignments():
    """Reassigns jobs that have sat in Assigned for longer than ACCEPT_WINDOW_MIN minutes.
    Runs when a dashboard loads, since Vercel has no background worker."""
    stale = run_query(
        f"""SELECT b.booking_id, b.technician_id
            FROM bookings b
            WHERE b.status = 'Assigned' AND b.technician_id IS NOT NULL
              AND (SELECT MAX(h.created_at) FROM booking_status_history h
                    WHERE h.booking_id = b.booking_id AND h.status = 'Assigned')
                  < NOW() - INTERVAL {int(ACCEPT_WINDOW_MIN)} MINUTE""",
        fetch=True
    ) or []
    for s in stale:
        release_and_reassign(s["booking_id"], s["technician_id"],
                             f"No response in {ACCEPT_WINDOW_MIN} minutes; reassigning")
