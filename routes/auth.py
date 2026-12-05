import re

from flask import Blueprint, request, jsonify, session
from werkzeug.security import generate_password_hash, check_password_hash
from database.connection import run_query

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")

# Where each role lands after a successful login
DASHBOARD_BY_ROLE = {
    "admin": "/admin/dashboard",
    "technician": "/technician/dashboard",
    "customer": "/customer",
}

EMAIL_RE = re.compile(r"^\S+@\S+\.\S+$")


def _clean_phone(raw):
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 12 and digits.startswith("91"):   # +91XXXXXXXXXX
        digits = digits[2:]
    return digits


def _error(message, status):
    return jsonify({"error": message}), status


# ------------------------------------------------------------------ register
def _coord(value, lo, hi):
    """Latitude / longitude from the browser, or None if missing or out of range."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if lo <= v <= hi else None


def _register(role, data):
    """Shared sign-up for customers and technicians.
    Admins can never be created here: only 'customer' and 'technician' pass."""
    if role not in ("customer", "technician"):
        return _error("Invalid account type", 400)

    name = (data.get("name") or "").strip()
    email = (data.get("email") or "").strip().lower()
    phone = _clean_phone(data.get("phone"))
    password = data.get("password") or ""
    address = (data.get("address") or "").strip()
    city = (data.get("city") or "").strip()
    pincode = re.sub(r"\D", "", data.get("pincode") or "")
    lat = _coord(data.get("latitude"), -90, 90)
    lng = _coord(data.get("longitude"), -180, 180)
    if lat is None or lng is None:
        lat = lng = None

    if not name:
        return _error("Please enter your full name", 400)
    if not EMAIL_RE.match(email):
        return _error("Please enter a valid email address", 400)
    if len(phone) != 10:
        return _error("Please enter a 10-digit mobile number", 400)
    if len(password) < 6:
        return _error("Password must be at least 6 characters", 400)
    if role == "customer" and not address:
        return _error("Please enter your house / street address", 400)
    if not city:
        return _error("Please enter your city", 400)
    if len(pincode) != 6:
        return _error("Please enter a 6-digit pincode", 400)

    if run_query("SELECT user_id FROM users WHERE email = %s", (email,), fetch_one=True):
        return _error("An account with this email already exists", 409)
    if run_query("SELECT user_id FROM users WHERE phone = %s", (phone,), fetch_one=True):
        return _error("An account with this mobile number already exists", 409)

    password_hash = generate_password_hash(password)

    user_id = run_query(
        """INSERT INTO users (name, email, phone, password_hash, role)
           VALUES (%s, %s, %s, %s, %s)""",
        (name, email, phone, password_hash, role),
        commit=True,
    )

    if role == "customer":
        # customers table is a 1:1 extension of users - same id
        run_query("INSERT INTO customers (customer_id) VALUES (%s)", (user_id,), commit=True)
        # Address + location, used to find nearby technicians. Needs the new
        # customers columns; if they are missing the account is still created.
        try:
            run_query(
                """UPDATE customers
                   SET address = %s, city = %s, pincode = %s, latitude = %s, longitude = %s
                   WHERE customer_id = %s""",
                (address, city, pincode, lat, lng, user_id),
                commit=True,
            )
        except Exception as exc:
            print("register: customer address not saved:", exc)
    else:
        service_area = (data.get("service_area") or "").strip() or f"{city} {pincode}"
        run_query(
            """INSERT INTO technicians (technician_id, service_area, latitude, longitude)
               VALUES (%s, %s, %s, %s)""",
            (user_id, service_area, lat, lng),
            commit=True,
        )
        try:
            run_query(
                "UPDATE technicians SET city = %s, pincode = %s WHERE technician_id = %s",
                (city, pincode, user_id),
                commit=True,
            )
        except Exception as exc:
            print("register: technician city/pincode not saved:", exc)

    return jsonify({"message": "Account created", "user_id": user_id, "role": role}), 201

def _payload():
    """Read the sign-up data whether it was sent as JSON or as a form."""
    data = request.get_json(force=True, silent=True)
    if not data:
        data = request.form.to_dict()
    return data or {}

@auth_bp.route("/register", methods=["POST"])
def register():
    """Used by the /register page. Body: { role, name, email, phone, password, ... }"""
    data = _payload()
    return _register((data.get("role") or "customer").strip().lower(), data)


@auth_bp.route("/register/customer", methods=["POST"])
def register_customer():
    return _register("customer", _payload())


@auth_bp.route("/register/technician", methods=["POST"])
def register_technician():
    return _register("technician", _payload())
    
# --------------------------------------------------------------------- login
def _authenticate(identifier, password):
    """identifier = email OR 10-digit mobile number.
    Returns (user, error_response). Exactly one of them is None."""
    identifier = (identifier or "").strip()
    if not identifier or not password:
        return None, _error("Email and password are required", 400)

    if "@" in identifier:
        user = run_query(
            "SELECT user_id, name, password_hash, role, status FROM users WHERE email = %s",
            (identifier.lower(),),
            fetch_one=True,
        )
    else:
        user = run_query(
            "SELECT user_id, name, password_hash, role, status FROM users WHERE phone = %s",
            (_clean_phone(identifier),),
            fetch_one=True,
        )

    if not user or not check_password_hash(user["password_hash"], password):
        return None, _error("Invalid email or password", 401)

    if user["status"] == "inactive":
        return None, _error("This account has been deactivated", 403)

    return user, None


def _start_session(user):
    session.clear()
    session["user_id"] = user["user_id"]
    session["role"] = user["role"]


@auth_bp.route("/login", methods=["POST"])
def login():
    """Shared login for customer and technician (admins use /admin-login).
    Accepts { identifier | email, password, role? }."""
    data = request.get_json(force=True, silent=True) or {}
    identifier = data.get("identifier") or data.get("email")
    user, error = _authenticate(identifier, data.get("password"))
    if error:
        return error

    # The tab the person picked must match the real account type.
    picked = (data.get("role") or "").strip().lower()
    if picked in ("customer", "technician") and picked != user["role"]:
        if user["role"] == "admin":
            return _error("Admins sign in on the admin page", 403)
        return _error(f"This is a {user['role']} account. Choose the {user['role'].title()} tab.", 403)

    _start_session(user)

    return jsonify({
        "message": "Login successful",
        "user_id": user["user_id"],
        "name": user["name"],
        "role": user["role"],
        "redirect": DASHBOARD_BY_ROLE.get(user["role"], "/"),
    })


@auth_bp.route("/admin-login", methods=["POST"])
def admin_login():
    """Used by /admin/login. Only the admin account can sign in here;
    customers and technicians get the same generic error as a wrong password."""
    data = request.get_json(force=True, silent=True) or {}
    user, error = _authenticate(data.get("email"), data.get("password"))
    if error:
        return error

    if user["role"] != "admin":
        return _error("Invalid email or password", 401)

    _start_session(user)

    return jsonify({
        "message": "Login successful",
        "user_id": user["user_id"],
        "name": user["name"],
        "role": "admin",
        "redirect": "/admin/dashboard",
    })


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"message": "Logged out"})
