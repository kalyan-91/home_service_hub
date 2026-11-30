from functools import wraps

from flask import Blueprint, jsonify, redirect, render_template, request, session

from database.connection import run_query

admin_services_bp = Blueprint("admin_services", __name__)

# service_id is returned as "id" because the admin page expects that name.
COLUMNS = (
    "service_id AS id, name, category, description, required_skill, "
    "min_price, max_price, duration_mins, warranty_days, emergency_pct, is_active"
)


def admin_required(view):
    """TODO: change this check to match how your admin login stores the session."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            return jsonify({"error": "Admin access only"}), 403
        return view(*args, **kwargs)
    return wrapper


def fmt_money(n):
    return f"₹{int(n):,}" if float(n) == int(n) else f"₹{n:,.2f}"


def fmt_duration(mins):
    if mins < 60:
        return f"{mins} mins"
    if mins % 60 == 0:
        h = mins // 60
        return "1 hour" if h == 1 else f"{h} hours"
    return f"{mins / 60:.1f} hours"


def clean(data):
    """Validate the JSON sent by the admin page. Returns (values, error)."""
    try:
        v = {
            "name": str(data.get("name", "")).strip()[:120],
            "category": str(data.get("category", "")).strip()[:50],
            "description": str(data.get("description", "")).strip()[:200],
            "required_skill": str(data.get("required_skill", "")).strip()[:100],
            "min_price": float(data.get("min_price", 0)),
            "max_price": float(data.get("max_price", 0)),
            "duration_mins": int(data.get("duration_mins", 60)),
            "warranty_days": int(data.get("warranty_days", 0)),
            "emergency_pct": int(data.get("emergency_pct", 0)),
            "is_active": 1 if data.get("is_active") else 0,
        }
    except (TypeError, ValueError):
        return None, "Invalid number in the form"

    if not v["name"] or not v["category"]:
        return None, "Name and category are required"
    if v["min_price"] < 0 or v["min_price"] > v["max_price"]:
        return None, "Min price cannot be higher than max price"
    if v["duration_mins"] < 1 or not 0 <= v["emergency_pct"] <= 100:
        return None, "Check duration and emergency surcharge"

    # Technician matching uses required_skill, so default it to the category.
    v["required_skill"] = v["required_skill"] or v["category"]
    # Keep the old text columns in sync so the public website keeps working.
    v["price_range"] = f"{fmt_money(v['min_price'])} - {fmt_money(v['max_price'])}"
    v["estimated_duration"] = fmt_duration(v["duration_mins"])
    return v, None


def params(v):
    return (v["name"], v["category"], v["description"], v["required_skill"],
            v["price_range"], v["estimated_duration"], v["min_price"], v["max_price"],
            v["duration_mins"], v["warranty_days"], v["emergency_pct"], v["is_active"])


# ---- Admin page -------------------------------------------------------------
@admin_services_bp.route("/admin/services")
def services_page():
    if session.get("role") != "admin":
        return redirect("/admin/login")  # TODO: use your real admin login URL
    return render_template("admin/admin_services.html")


# ---- JSON API ---------------------------------------------------------------
@admin_services_bp.route("/admin/api/services", methods=["GET"])
@admin_required
def admin_list():
    rows = run_query(f"SELECT {COLUMNS} FROM services ORDER BY category, name", fetch=True)
    return jsonify(rows)


@admin_services_bp.route("/admin/api/services", methods=["POST"])
@admin_required
def admin_create():
    v, err = clean(request.get_json(silent=True) or {})
    if err:
        return jsonify({"error": err}), 400
    run_query(
        "INSERT INTO services (name, category, description, required_skill, price_range, "
        "estimated_duration, min_price, max_price, duration_mins, warranty_days, "
        "emergency_pct, is_active) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        params(v),
    )
    return jsonify({"ok": True}), 201


@admin_services_bp.route("/admin/api/services/<int:service_id>", methods=["PUT"])
@admin_required
def admin_update(service_id):
    v, err = clean(request.get_json(silent=True) or {})
    if err:
        return jsonify({"error": err}), 400
    run_query(
        "UPDATE services SET name=%s, category=%s, description=%s, required_skill=%s, "
        "price_range=%s, estimated_duration=%s, min_price=%s, max_price=%s, "
        "duration_mins=%s, warranty_days=%s, emergency_pct=%s, is_active=%s "
        "WHERE service_id=%s",
        params(v) + (service_id,),
    )
    return jsonify({"ok": True})


@admin_services_bp.route("/admin/api/services/<int:service_id>", methods=["DELETE"])
@admin_required
def admin_delete(service_id):
    try:
        run_query("DELETE FROM services WHERE service_id = %s", (service_id,))
    except Exception:
        # Usually a foreign key: the service already has bookings.
        return jsonify({"error": "Service has bookings. Disable it instead."}), 409
    return jsonify({"ok": True})
