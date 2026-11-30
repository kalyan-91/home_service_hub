from datetime import timedelta

from flask import Blueprint, current_app, jsonify, redirect, render_template, session

from database.connection import run_query

admin_analytics_bp = Blueprint("admin_analytics", __name__)

# Platform commission taken from each completed booking. Change this number if needed.
COMMISSION_PCT = 10

# A booking may store the service directly, or only through its service request.
SERVICE_JOIN = (
    "FROM bookings b "
    "LEFT JOIN service_requests r ON r.request_id = b.request_id "
    "LEFT JOIN services s ON s.service_id = COALESCE(b.service_id, r.service_id) "
)

COMPLETED_REVENUE = (
    "COALESCE(SUM(CASE WHEN b.status = 'Completed' THEN b.service_cost ELSE 0 END), 0)"
)


def num(value):
    return float(value or 0)


def group_by_period(daily, key_of, label_of):
    """Add up daily rows into days, weeks or months. Keeps the latest 12."""
    groups = {}
    for row in daily:
        if not row["d"]:
            continue
        key = key_of(row["d"])
        g = groups.setdefault(
            key, {"label": label_of(key), "bookings": 0, "completed": 0, "revenue": 0.0}
        )
        g["bookings"] += int(row["bookings"])
        g["completed"] += int(row["completed"] or 0)
        g["revenue"] += num(row["revenue"])
    return [groups[k] for k in sorted(groups)][-12:]


def build_report():
    daily = run_query(
        "SELECT DATE(b.booking_date) AS d, COUNT(*) AS bookings, "
        "SUM(CASE WHEN b.status = 'Completed' THEN 1 ELSE 0 END) AS completed, "
        f"{COMPLETED_REVENUE} AS revenue "
        "FROM bookings b GROUP BY DATE(b.booking_date) ORDER BY d",
        fetch=True,
    )
    services = run_query(
        "SELECT COALESCE(s.name, 'Not specified') AS name, COUNT(*) AS bookings, "
        f"{COMPLETED_REVENUE} AS revenue {SERVICE_JOIN}"
        "GROUP BY COALESCE(s.name, 'Not specified') "
        "ORDER BY bookings DESC, revenue DESC LIMIT 8",
        fetch=True,
    )
    categories = run_query(
        "SELECT COALESCE(s.category, 'Not specified') AS name, COUNT(*) AS bookings, "
        f"{COMPLETED_REVENUE} AS revenue {SERVICE_JOIN}"
        "GROUP BY COALESCE(s.category, 'Not specified') "
        "ORDER BY bookings DESC, revenue DESC LIMIT 8",
        fetch=True,
    )
    technicians = run_query(
        "SELECT t.technician_id AS id, u.name AS name, COUNT(b.booking_id) AS bookings, "
        "SUM(CASE WHEN b.status = 'Completed' THEN 1 ELSE 0 END) AS completed, "
        "SUM(CASE WHEN b.status = 'Cancelled' THEN 1 ELSE 0 END) AS cancelled, "
        f"{COMPLETED_REVENUE} AS revenue "
        "FROM technicians t "
        "JOIN users u ON u.user_id = t.technician_id "
        "LEFT JOIN bookings b ON b.technician_id = t.technician_id "
        "GROUP BY t.technician_id, u.name",
        fetch=True,
    )
    ratings = run_query(
        "SELECT technician_id AS id, AVG(rating) AS rating, COUNT(*) AS reviews "
        "FROM reviews GROUP BY technician_id",
        fetch=True,
    )

    for row in services + categories:
        row["bookings"] = int(row["bookings"])
        row["revenue"] = num(row["revenue"])

    rating_of = {r["id"]: r for r in ratings}
    for t in technicians:
        r = rating_of.get(t["id"])
        t["bookings"] = int(t["bookings"])
        t["completed"] = int(t["completed"] or 0)
        t["cancelled"] = int(t["cancelled"] or 0)
        t["revenue"] = num(t["revenue"])
        t["rating"] = round(num(r["rating"]), 1) if r else None
        t["reviews"] = int(r["reviews"]) if r else 0
    technicians.sort(key=lambda t: (-t["completed"], -(t["rating"] or 0), str(t["name"])))

    total = sum(int(r["bookings"]) for r in daily)
    completed = sum(int(r["completed"] or 0) for r in daily)
    revenue = sum(num(r["revenue"]) for r in daily)

    return {
        "commission_pct": COMMISSION_PCT,
        "totals": {
            "bookings": total,
            "completed": completed,
            "revenue": revenue,
            "commission": round(revenue * COMMISSION_PCT / 100, 2),
        },
        "day": group_by_period(daily, lambda d: d, lambda d: d.strftime("%d %b %Y")),
        "week": group_by_period(
            daily,
            lambda d: d - timedelta(days=d.weekday()),
            lambda d: "Week of " + d.strftime("%d %b %Y"),
        ),
        "month": group_by_period(
            daily, lambda d: d.replace(day=1), lambda d: d.strftime("%b %Y")
        ),
        "services": services,
        "categories": categories,
        "technicians": technicians,
    }


@admin_analytics_bp.route("/admin/analytics")
def analytics_page():
    if session.get("role") != "admin":
        return redirect("/admin/login")
    return render_template("admin/admin_analytics.html")


@admin_analytics_bp.route("/admin/api/analytics")
def analytics_data():
    if session.get("role") != "admin":
        return jsonify({"error": "Admin access only"}), 403
    try:
        return jsonify(build_report())
    except Exception as e:
        current_app.logger.exception("Analytics failed")
        return jsonify({"error": str(e)}), 500
