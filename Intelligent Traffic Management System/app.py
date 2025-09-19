# app.py
from flask import Flask, render_template, jsonify, redirect, url_for, send_from_directory
from datetime import datetime, timedelta
from werkzeug.exceptions import RequestEntityTooLarge
import os

from db import db
from signup import auth_bp
from user_dashboard import dashboard_bp   # serves /dashboard (and any dashboard APIs)
from signin import signin_bp              # serves /signin and /auth/signin
from incidents import incidents_bp        # serves /incidents and /api/incidents
from admin import admin_bp  # NEW



def create_app():
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")

    # --- File uploads ---
    app.config["UPLOAD_FOLDER"] = os.path.join(app.root_path, "uploads")
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10MB
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    @app.route("/uploads/<path:filename>")
    def uploads(filename):
        # Serve user-uploaded images (e.g., incident photos)
        return send_from_directory(app.config["UPLOAD_FOLDER"], filename)

    # --- Session lifetime (optional "Remember me") ---
    # If signin sets session.permanent = True, this controls cookie duration:
    app.permanent_session_lifetime = timedelta(days=30)

    # --- Blueprints ---
    app.register_blueprint(auth_bp, url_prefix="/api/auth")
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(signin_bp)
    app.register_blueprint(incidents_bp)
    app.register_blueprint(admin_bp)  # serves /admin and /api/admin/*

    # --- Pages ---
    @app.route("/")
    def home():
        return render_template("index.html")

    @app.route("/signup")
    def signup_page():
        return render_template("signup.html")

    # NOTE: Do NOT define /signin here; signin_bp already serves /signin
    # Legacy redirects for old static filenames:
    @app.route("/signup.html")
    def signup_html_legacy():
        return redirect(url_for("signup_page"), code=301)

    @app.route("/signin.html")
    def signin_html_legacy():
        return redirect(url_for("signin.signin_page"), code=301)

    @app.route("/favicon.ico")
    def favicon():
        return send_from_directory(app.static_folder, "favicon.ico", mimetype="image/x-icon")

    @app.route("/healthz")
    def health():
        return jsonify(status="ok", time=datetime.utcnow().isoformat() + "Z")

    # --- Error handlers ---
    @app.errorhandler(RequestEntityTooLarge)
    def handle_413(e):
        # Triggered when an upload exceeds MAX_CONTENT_LENGTH
        return jsonify(error="File too large. Max size is 10MB."), 413

    return app


if __name__ == "__main__":
    app = create_app()
    # Use 127.0.0.1 for local-only; change to "0.0.0.0" to allow LAN access.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=True)
