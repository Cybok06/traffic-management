# signin.py
import re
from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, session, jsonify
from werkzeug.security import check_password_hash
from werkzeug.routing import BuildError
from db import db

signin_bp = Blueprint("signin", __name__)

users = db["users"]

USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
PHONE_KEEP = re.compile(r"[0-9+]")  # keep digits and leading +

def normalize_username(u: str) -> str:
    return (u or "").strip().lower()

def normalize_phone(p: str) -> str:
    """Keep + and digits only; ensure '+' only at start if present."""
    if not p:
        return ""
    p = "".join(PHONE_KEEP.findall(p.strip()))
    if p.count("+") > 1:
        p = "+" + p.replace("+", "")
    if "+" in p and not p.startswith("+"):
        p = p.replace("+", "")
    return p

def _is_ajax(req) -> bool:
    return req.headers.get("X-Requested-With", "").lower() == "xmlhttprequest" or req.is_json

def _public_user(doc) -> dict:
    return {
        "id": str(doc["_id"]),
        "username": doc.get("username"),
        "role": doc.get("role", "user"),
        "phone": doc.get("phone") or "",
        "phone_norm": doc.get("phone_norm") or "",
    }

def _redirect_for_role(role: str) -> str:
    """Return a URL (string) to redirect to based on role."""
    role = (role or "user").lower()
    if role == "admin":
        # Try a named endpoint first, fall back to hard path.
        try:
            return url_for("admin.admin_dashboard")   # if your admin blueprint exposes this
        except BuildError:
            try:
                return url_for("admin.dashboard")     # alternative common name
            except BuildError:
                return "/admin"
    # default user path
    try:
        return url_for("dashboard.dashboard_page")
    except BuildError:
        return "/dashboard"

@signin_bp.get("/signin")
def signin_page():
    # You can prefill identifier via /signin?id=kojo_dev
    identifier = request.args.get("id", "")
    return render_template("signin.html", error=None, identifier=identifier)

@signin_bp.post("/auth/signin")
def signin_action():
    # Accept form OR JSON
    if request.is_json:
        payload = request.get_json(silent=True) or {}
        identifier = (payload.get("identifier") or "").strip()
        password   = (payload.get("password") or "").strip()
        remember   = bool(payload.get("remember"))
    else:
        identifier = (request.form.get("identifier") or "").strip()
        password   = (request.form.get("password") or "").strip()
        remember   = request.form.get("remember") in ("on", "1", "true", "True")

    if not identifier or not password:
        if _is_ajax(request):
            return jsonify(error="Please enter your username/phone and password."), 400
        return render_template("signin.html",
                               error="Please enter your username/phone and password.",
                               identifier=identifier), 400

    # Decide whether it's a phone or username
    is_phone_like = bool(re.fullmatch(r"\+?[0-9\-\s]{7,20}", identifier))
    if is_phone_like:
        q = {"phone_norm": normalize_phone(identifier)}
    else:
        q = {"username": normalize_username(identifier)}

    user = users.find_one(q)
    if not user or not check_password_hash(user.get("password_hash", ""), password):
        if _is_ajax(request):
            return jsonify(error="Invalid credentials."), 401
        return render_template("signin.html",
                               error="Invalid credentials.",
                               identifier=identifier), 401

    # ---- Login OK → set session (including phone + phone_norm) ----
    session["uid"] = str(user["_id"])
    session["username"] = user.get("username")
    session["role"] = user.get("role", "user")
    session["phone"] = user.get("phone") or ""           # raw phone as entered on signup
    session["phone_norm"] = user.get("phone_norm") or "" # normalized for SMS lookups
    session["signed_in_at"] = datetime.utcnow().isoformat() + "Z"
    # Persist cookie if "Remember me" checked (configure lifetime in app if needed)
    session.permanent = bool(remember)

    # Where to go next based on role
    redirect_url = _redirect_for_role(session["role"])

    if _is_ajax(request):
        return jsonify(message="Signed in",
                       user=_public_user(user),
                       redirect=redirect_url), 200

    return redirect(redirect_url)

@signin_bp.get("/logout")
def logout():
    session.clear()
    # send back to sign in
    if _is_ajax(request):
        return jsonify(message="signed out"), 200
    return redirect(url_for("signin.signin_page"))

# Optional: small helper for frontend to know who is logged in
@signin_bp.get("/api/me")
def me():
    if "uid" not in session:
        return jsonify(error="not signed in"), 401
    return jsonify(
        id=session.get("uid"),
        username=session.get("username"),
        role=session.get("role", "user"),
        phone=session.get("phone"),
        phone_norm=session.get("phone_norm"),
        signed_in_at=session.get("signed_in_at"),
    )
