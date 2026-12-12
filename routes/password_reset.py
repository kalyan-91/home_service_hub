import hashlib
import secrets
import traceback

from flask import Blueprint, jsonify, render_template, request
from werkzeug.security import generate_password_hash

from database.connection import run_query
from services.mailer import send_email, mail_configured

password_reset_bp = Blueprint("password_reset", __name__)

TOKEN_MINUTES = 30        # how long the reset link works
RESEND_SECONDS = 120      # wait time before another link can be requested
MIN_PASSWORD_LENGTH = 8
GENERIC_MESSAGE = "If an account exists for that email, a reset link has been sent."


def _hash_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@password_reset_bp.route("/forgot-password")
def forgot_password_page():
    return render_template("auth/forgot_password.html")


@password_reset_bp.route("/reset-password")
def reset_password_page():
    return render_template("auth/reset_password.html")


@password_reset_bp.route("/api/password/forgot", methods=["POST"])
def forgot_password_api():
    email = ((request.get_json(silent=True) or {}).get("email") or "").strip().lower()
    if not email or "@" not in email:
        return jsonify({"error": "Enter a valid email address"}), 400

    if not mail_configured():
        return jsonify({"error": "Password reset email is not set up yet. Please contact the admin."}), 503

    # Always return the same message, so people can't find out which emails have accounts.
    user = run_query("SELECT user_id, name FROM users WHERE LOWER(email) = %s", (email,), fetch_one=True)
    if not user:
        return jsonify({"ok": True, "message": GENERIC_MESSAGE})

    recent = run_query(
        f"""SELECT reset_id FROM password_resets
            WHERE user_id = %s AND created_at >= NOW() - INTERVAL {int(RESEND_SECONDS)} SECOND""",
        (user["user_id"],), fetch_one=True)
    if recent:
        return jsonify({"ok": True, "message": GENERIC_MESSAGE})

    token = secrets.token_urlsafe(32)
    run_query(
        f"""INSERT INTO password_resets (user_id, token_hash, expires_at, created_at)
            VALUES (%s, %s, NOW() + INTERVAL {int(TOKEN_MINUTES)} MINUTE, NOW())""",
        (user["user_id"], _hash_token(token)), commit=True)

    base_url = request.host_url.rstrip("/")
    link = f"{base_url}/reset-password?token={token}"
    body = (
        f"Hello {user['name'] or ''},\n\n"
        f"We received a request to reset your HomeService OS password.\n\n"
        f"Open this link to choose a new password (valid for {TOKEN_MINUTES} minutes):\n{link}\n\n"
        f"If you did not ask for this, you can ignore this email. Your password will not change."
    )
    try:
        send_email(email, "Reset your HomeService OS password", body)
    except Exception as e:
        # Show the real reason in the Vercel logs
        print("MAIL ERROR:", repr(e))
        traceback.print_exc()
        # Remove the unused token so the user can retry immediately
        run_query(
            "DELETE FROM password_resets WHERE user_id = %s AND used_at IS NULL",
            (user["user_id"],), commit=True)
        return jsonify({"error": "Could not send the email right now. Please try again in a few minutes."}), 502

    return jsonify({"ok": True, "message": GENERIC_MESSAGE})


@password_reset_bp.route("/api/password/reset", methods=["POST"])
def reset_password_api():
    data = request.get_json(silent=True) or {}
    token = (data.get("token") or "").strip()
    password = data.get("password") or ""

    if not token:
        return jsonify({"error": "This reset link is missing its code. Request a new one."}), 400
    if len(password) < MIN_PASSWORD_LENGTH:
        return jsonify({"error": f"Password must be at least {MIN_PASSWORD_LENGTH} characters"}), 400

    row = run_query(
        """SELECT reset_id, user_id FROM password_resets
           WHERE token_hash = %s AND used_at IS NULL AND expires_at > NOW()""",
        (_hash_token(token),), fetch_one=True)
    if not row:
        return jsonify({"error": "This reset link is invalid or has expired. Request a new one."}), 400

    run_query("UPDATE users SET password_hash = %s WHERE user_id = %s",
              (generate_password_hash(password), row["user_id"]), commit=True)
    # Use this link once, and cancel any other links that were issued for this account.
    run_query("UPDATE password_resets SET used_at = NOW() WHERE user_id = %s AND used_at IS NULL",
              (row["user_id"],), commit=True)

    return jsonify({"ok": True, "message": "Password changed. You can now sign in with your new password."})
