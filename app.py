from routes.remote_booking import remote_booking_bp
from routes.job_otp import job_otp_bp
from routes.customer_warranty import customer_warranty_bp
from routes.customer_changes import customer_changes_bp
from routes.customer_search import customer_search_bp
from routes.price_estimator import price_estimator_bp
from datetime import timedelta
from functools import wraps

from flask import Flask, jsonify, render_template, send_from_directory, session, redirect, request
from flask.json.provider import DefaultJSONProvider
from config import Config
from database.connection import get_pool

from routes.booking_live import booking_live_bp
from routes.auth import auth_bp
from routes.customer import customer_bp
from routes.technician import technician_bp
from routes.technicians_public import technicians_public_bp
from routes.services import services_bp
from routes.admin import admin_bp
from routes.booking import booking_bp
from routes.move import move_bp
from routes.move_customer import move_customer_bp
from routes.payments import payments_bp
from routes.reviews import reviews_bp
from services.maintenance import maintenance_bp
from routes.admin_services import admin_services_bp
from routes.admin_analytics import admin_analytics_bp
from routes.admin_assignments import admin_assignments_bp
from routes.admin_complaints import admin_complaints_bp
from routes.admin_offers import admin_offers_bp


class CustomJSONProvider(DefaultJSONProvider):
    """MySQL TIME columns come back as timedelta, which Flask can't serialize by default."""

    @staticmethod
    def default(o):
        if isinstance(o, timedelta):
            return str(o)
        return DefaultJSONProvider.default(o)


def admin_required(f):
    """Only a logged-in user whose role is 'admin' may open the page."""
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get("role") != "admin":
            if request.path.startswith("/api/"):
                return jsonify({"error": "Admin access required"}), 403
            return redirect("/admin/login")
        return f(*args, **kwargs)
    return wrapper


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    # Needed for sessions. Uses SECRET_KEY from config.py if you have one.
    app.secret_key = app.config.get("SECRET_KEY") or "change-this-to-a-long-random-string"
    app.json = CustomJSONProvider(app)


    # ---------------------------------------------------------------
    # Lock every admin API route to the admin role.
    # The login endpoint itself is skipped so you can still sign in.
    # ---------------------------------------------------------------
    @admin_bp.before_request
    def only_admin_for_admin_apis():
        endpoint = (request.endpoint or "").lower()
        if "login" in endpoint or "logout" in endpoint:
            return None
        if session.get("role") != "admin":
            return jsonify({"error": "Admin access required"}), 403

    app.register_blueprint(auth_bp)
    app.register_blueprint(customer_bp)
    app.register_blueprint(technician_bp)
    app.register_blueprint(technicians_public_bp)
    app.register_blueprint(services_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(booking_bp)
    app.register_blueprint(move_bp)
    app.register_blueprint(payments_bp)
    app.register_blueprint(maintenance_bp)
    app.register_blueprint(reviews_bp)
    app.register_blueprint(move_customer_bp)
    app.register_blueprint(booking_live_bp)
    

    # Makes {{ current_user_id }} available in every template, so pages can set
    # window.CURRENT_USER_ID = {{ current_user_id | tojson }};
    @app.context_processor
    def inject_user():
        return {
            "current_user_id": session.get("user_id"),
            "current_role": session.get("role"),
        }
    # Base link opens the navigation hub page (templates/base.html)
    @app.route("/")
    def home():
        return render_template("home.html")

    # Backend health check moved here
    @app.route("/health")
    def health_check():
        return jsonify({"status": "HomeService OS backend is running"})

    # ---------------------------------------------------------------
    # Page routes — serve the HTML templates
    # ---------------------------------------------------------------

    # Admin dashboard: only opens after a correct admin login
    @app.route("/admin/dashboard")
    @admin_required
    def admin_dashboard_page():
        return render_template("admin/dashboard.html")

    # Admin login page
    @app.route("/admin/login")
    def admin_login_page():
        # Already signed in as admin: go straight to the dashboard
        if session.get("role") == "admin":
            return redirect("/admin/dashboard")
        return render_template("auth/admin_login.html")

    # Admin logout
    @app.route("/admin/logout")
    def admin_logout():
        session.clear()
        return redirect("/admin/login")

    # Customer dashboard (templates/customer/customer.html).
    # Uses the same login check as /bookings and /payments, plus the customer
    # role, because every /api/customer/* call the page makes requires it.
    @app.route("/customer/remote")
    def customer_remote_page():
        if "user_id" not in session or session.get("role") != "customer":
            return jsonify({"error": "Please log in as a customer first"}), 401
        return render_template(
            "customer/customer_remote.html",
            relationships=["Family member", "Friend", "Neighbour", "Tenant", "Employee", "Caretaker", "Other"],
        )

    @app.route("/account")
    def account_page():
        if "user_id" in session:
            role = session.get("role")
            if role == "technician":
                return redirect("/technician/dashboard")
            if role == "admin":
                return redirect("/admin/dashboard")
            return redirect("/customer")
        return render_template("auth/account_choice.html")
        
    @app.route("/customer")
    def customer_page():
        if "user_id" not in session or session.get("role") != "customer":
            # No login page yet: show a clear message instead of redirecting to "/".
            # When you have one, use: return redirect("/your-login-url")
            return jsonify({"error": "Please log in as a customer first"}), 401
        return render_template("customer/customer.html")

    @app.route("/reviews/submit")
    def review_page():
        return render_template("reviews/submit.html")

    @app.route("/technicians")
    def technicians_page():
        return render_template("technician/listing.html")

    # Uncomment once templates/technicians/detail.html exists
    # (the technician cards link to /technicians/<id>):
    #
    # @app.route("/technicians/<int:technician_id>")
    # def technician_detail_page(technician_id):
    #     return render_template("technicians/detail.html")

    # Services catalog (templates/services/catalog.html).
    # NOTE: make sure this exact file in templates/services/ on the server
    # is the one you're editing locally — a single route only reflects
    # whatever is actually deployed there.
    @app.route("/services")
    def services_catalog_page():
        return render_template("services/catalog.html")

    @app.route("/services/<int:service_id>")
    def services_detail_page(service_id):
        return render_template("services/detail.html")

    @app.route("/bookings")
    @app.route("/bookings")
    def my_bookings_page():
        if "user_id" not in session:
            return jsonify({"error": "Please log in first"}), 401
        try:
            return render_template("customer/manage_bookings.html")
        except Exception:
            import traceback
            return "<pre>" + traceback.format_exc() + "</pre>", 500

    @app.route("/payments")
    def payments_page():
        if "user_id" not in session:
            # No login page yet: show a clear message instead of redirecting to "/".
            # When you have one, use: return redirect("/your-login-url")
            return jsonify({"error": "Please log in first"}), 401
        return render_template("payments/summary.html")

    # CHECK: the URL must match the link your service detail page uses to open the
    # wizard (it keeps the ?service_id=... query string, e.g. /bookings/new?service_id=3).
    @app.route("/bookings/new")
    def booking_request_page():
        if "user_id" not in session:
            return jsonify({"error": "Please log in first"}), 401
        return render_template("booking/request_flow.html")

    @app.route("/technician/dashboard")
    def technician_dashboard_page():
        try:
            return render_template("dashboards/technician_dashboard.html")
        except Exception:
            import traceback
            return "<pre>" + traceback.format_exc() + "</pre>", 500
    @app.route("/technician/profile")
    def technician_profile_page():
        if "user_id" not in session or session.get("role") != "technician":
            return jsonify({"error": "Please log in as a technician first"}), 401
        return render_template("technician/profile.html")

    @app.route("/technician/login")
    def technician_login_page():
        return render_template("auth/technician_login.html")

    @app.route("/login")
    def login_page():
        return render_template("auth/auth.html")
        
    @app.route("/register")
    def register_page():
        return render_template("auth/auth.html")

    @app.route("/bookings/<int:booking_id>/track")
    def booking_track_page(booking_id):
        if "user_id" not in session:
            return redirect(f"/login?next=/bookings/{booking_id}/track")
        return render_template("customer/manage_bookings.html")
    @app.route("/bookings/suggest")
    def booking_suggest_page():
        return render_template("booking/suggest.html")


    # ---------------------------------------------------------------
    # Serve CSS from styles/css (Flask's default static folder only
    # covers the top-level "static" directory, so this extra route
    # lets templates reference /styles/css/<file>.css)
    # ---------------------------------------------------------------

    @app.route("/styles/css/<path:filename>")
    def styles_css(filename):
        return send_from_directory("styles/css", filename)

    # Same idea for JavaScript: templates reference /styles/js/<file>.js
    # (used by templates/base.html -> home.js and the customer dashboard)
    @app.route("/styles/js/<path:filename>")
    def styles_js(filename):
        return send_from_directory("styles/js", filename)
    app.register_blueprint(admin_services_bp)
    app.register_blueprint(admin_analytics_bp)
    app.register_blueprint(admin_assignments_bp)
    app.register_blueprint(admin_complaints_bp)
    app.register_blueprint(admin_offers_bp)
    app.register_blueprint(customer_search_bp)
    app.register_blueprint(price_estimator_bp)
    app.register_blueprint(customer_changes_bp)
    app.register_blueprint(customer_warranty_bp)
    app.register_blueprint(job_otp_bp)
    app.register_blueprint(remote_booking_bp)
    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True, port=5000)
