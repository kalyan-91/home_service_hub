from functools import wraps

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, session

from database.connection import run_query

admin_offers_bp = Blueprint("admin_offers", __name__)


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
            current_app.logger.exception("Offer action failed")
            return fail(str(e), 500)
    return wrapper


def category_exists(name):
    return bool(run_query("SELECT service_id FROM services WHERE category = %s LIMIT 1",
                          (name,), fetch=True))


def percent():
    """Read a whole number from 0 to 90, or None if it is not valid."""
    try:
        value = int(str(body().get("discount_pct")))
    except ValueError:
        return None
    return value if 0 <= value <= 90 else None


BAD_PERCENT = "Discount must be a whole number from 0 to 90"


@admin_offers_bp.route("/admin/offers")
def offers_page():
    if session.get("role") != "admin":
        return redirect("/admin/login")
    return render_template("admin/admin_offers.html")


@admin_offers_bp.route("/admin/api/offers")
@admin_api
def offers_data():
    rows = run_query(
        "SELECT service_id AS id, name, category, min_price, max_price, discount_pct, "
        "is_active FROM services ORDER BY category, name", fetch=True)
    categories = {}
    for r in rows:
        r["min_price"] = float(r["min_price"] or 0)
        r["max_price"] = float(r["max_price"] or 0)
        c = categories.setdefault(r["category"] or "",
                                  {"name": r["category"] or "", "total": 0, "active": 0})
        c["total"] += 1
        c["active"] += 1 if r["is_active"] else 0
    return jsonify({"services": rows,
                    "categories": [c for c in categories.values() if c["name"]]})


@admin_offers_bp.route("/admin/api/offers/category/rename", methods=["POST"])
@admin_api
def category_rename():
    old = str(body().get("category", ""))
    new = str(body().get("new_name", "")).strip()[:50]
    if not new:
        return fail("Enter the new name")
    if not category_exists(old):
        return fail("Category not found", 404)
    # required_skill stays the same, so technician matching keeps working.
    run_query("UPDATE services SET category = %s WHERE category = %s", (new, old))
    return jsonify({"message": f"Renamed to {new}"})


@admin_offers_bp.route("/admin/api/offers/category/active", methods=["POST"])
@admin_api
def category_active():
    name = str(body().get("category", ""))
    active = 1 if body().get("active") else 0
    if not category_exists(name):
        return fail("Category not found", 404)
    run_query("UPDATE services SET is_active = %s WHERE category = %s", (active, name))
    return jsonify({"message": f"{name} {'enabled' if active else 'disabled'}"})


@admin_offers_bp.route("/admin/api/offers/category/discount", methods=["POST"])
@admin_api
def category_discount():
    name = str(body().get("category", ""))
    value = percent()
    if value is None:
        return fail(BAD_PERCENT)
    if not category_exists(name):
        return fail("Category not found", 404)
    run_query("UPDATE services SET discount_pct = %s WHERE category = %s", (value, name))
    return jsonify({"message": f"{value}% discount set for {name}"})


@admin_offers_bp.route("/admin/api/offers/service/<int:service_id>", methods=["POST"])
@admin_api
def service_discount(service_id):
    value = percent()
    if value is None:
        return fail(BAD_PERCENT)
    run_query("UPDATE services SET discount_pct = %s WHERE service_id = %s",
              (value, service_id))
    return jsonify({"message": f"{value}% discount saved"})
