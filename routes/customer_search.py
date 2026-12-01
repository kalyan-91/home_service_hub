from flask import Blueprint, jsonify, render_template, request
from database.connection import run_query

customer_search_bp = Blueprint("customer_search", __name__)

SORT_OPTIONS = {
    "popular": "bookings_count DESC, s.name ASC",
    "price_low": "eff_min ASC, s.name ASC",
    "price_high": "eff_min DESC, s.name ASC",
    "rating": "avg_rating DESC, s.name ASC",
    "name": "s.name ASC",
}


@customer_search_bp.route("/customer/search")
def search_page():
    return render_template("customer/search.html")


@customer_search_bp.route("/customer/api/search/services")
def search_services():
    q = (request.args.get("q") or "").strip()
    category = (request.args.get("category") or "").strip()
    sort = request.args.get("sort", "popular")

    try:
        max_price = float(request.args.get("max_price") or 0)
        min_rating = float(request.args.get("min_rating") or 0)
    except ValueError:
        return jsonify({"error": "Invalid filter value"}), 400

    order_by = SORT_OPTIONS.get(sort, SORT_OPTIONS["popular"])

    where = ["s.is_active = 1"]
    params = []

    if q:
        where.append("(s.name LIKE %s OR s.description LIKE %s OR s.category LIKE %s)")
        like = f"%{q}%"
        params += [like, like, like]

    if category:
        where.append("s.category = %s")
        params.append(category)

    if max_price > 0:
        where.append("ROUND(s.min_price * (100 - s.discount_pct) / 100) <= %s")
        params.append(max_price)

    sql = f"""
        SELECT s.service_id, s.name, s.description, s.category,
               s.min_price, s.max_price, s.discount_pct,
               s.warranty_days, s.duration_mins,
               ROUND(s.min_price * (100 - s.discount_pct) / 100) AS eff_min,
               ROUND(s.max_price * (100 - s.discount_pct) / 100) AS eff_max,
               COUNT(DISTINCT b.booking_id) AS bookings_count,
               ROUND(AVG(r.rating), 1) AS avg_rating
        FROM services s
        LEFT JOIN bookings b ON b.service_id = s.service_id
        LEFT JOIN reviews r ON r.booking_id = b.booking_id
        WHERE {' AND '.join(where)}
        GROUP BY s.service_id
        HAVING %s = 0 OR avg_rating >= %s
        ORDER BY {order_by}
    """
    params += [min_rating, min_rating]

    rows = run_query(sql, tuple(params), fetch=True) or []

    for s in rows:
        low = float(s["eff_min"] or 0)
        high = float(s["eff_max"] or 0)
        off = int(s["discount_pct"] or 0)
        s["price_text"] = f"₹{low:,.0f} - ₹{high:,.0f}"
        s["discount_text"] = f"{off}% off" if off else ""
        s["rating_text"] = str(s["avg_rating"]) if s["avg_rating"] is not None else "No reviews yet"

    return jsonify(rows)
