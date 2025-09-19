# signup.py  (updated to send welcome SMS on successful signup)
import os
import re
import requests
from urllib.parse import quote
from datetime import datetime
from flask import Blueprint, request, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from pymongo.errors import DuplicateKeyError
from bson import ObjectId
from db import db

auth_bp = Blueprint("auth", __name__)
users = db["users"]

# -------------------------
# Indexes (fresh + compatible)
# -------------------------
def ensure_indexes():
    # Clean up any previous attempts (ignore if missing)
    for ix in ("uniq_username", "uniq_phone_norm", "username_1", "phone_norm_1"):
        try:
            users.drop_index(ix)
        except Exception:
            pass

    # Unique username (we validate non-empty in code, so no partial needed)
    users.create_index([("username", 1)], name="uniq_username", unique=True)

    # Unique phone_norm. Use a partial filter that only checks existence/type
    users.create_index(
        [("phone_norm", 1)],
        name="uniq_phone_norm",
        unique=True,
        partialFilterExpression={"phone_norm": {"$exists": True, "$type": "string"}},
    )

    users.create_index([("created_at", 1)], name="created_at_idx")

ensure_indexes()

# -------------------------
# Validators / helpers
# -------------------------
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

def _msisdn_for_sms(phone_raw: str, phone_norm: str | None = None) -> str | None:
    """
    Produce digits-only MSISDN suitable for Arkesel.
    - Accepts either the original phone (display) or normalized one.
    - Converts leading '0' Ghana numbers (10 digits) to '233' + rest.
    """
    src = (phone_norm or phone_raw or "").strip().replace(" ", "").replace("-", "")
    if not src:
        return None
    if src.startswith("+"):
        src = src[1:]
    if src.startswith("0") and len(src) == 10:   # e.g. 0541234567 -> 233541234567
        src = "233" + src[1:]
    digits = "".join(ch for ch in src if ch.isdigit())
    if 10 <= len(digits) <= 15:
        return digits
    return None

def _send_sms(msisdn: str, message: str, *, sender: str = "TW") -> str:
    """
    Send SMS via Arkesel. Returns 'sent' | 'failed' | 'skipped'.
    Requires ARKESEL_API_KEY in environment.
    """
    api_key = os.environ.get("ARKESEL_API_KEY")
    if not api_key:
        print("[SMS] Skipped: ARKESEL_API_KEY not set.")
        return "skipped"
    try:
        url = (
            "https://sms.arkesel.com/sms/api?action=send-sms"
            f"&api_key={api_key}"
            f"&to={msisdn}"
            f"&from={sender}"
            f"&sms={quote(message)}"
        )
        resp = requests.get(url, timeout=12)
        if resp.status_code == 200 and '"code":"ok"' in resp.text.lower():
            return "sent"
        print("[SMS] Failed:", resp.status_code, resp.text[:200])
        return "failed"
    except Exception as e:
        print("[SMS] Error:", e)
        return "failed"

def public_user(doc) -> dict:
    return {
        "id": str(doc["_id"]),
        "username": doc.get("username"),
        "phone": doc.get("phone"),
        "role": doc.get("role", "user"),
        "created_at": doc.get("created_at").isoformat() + "Z" if doc.get("created_at") else None,
    }

# -------------------------
# POST /api/auth/signup
# -------------------------
@auth_bp.route("/signup", methods=["POST"])
def signup():
    data = request.get_json(silent=True) or {}
    username = normalize_username(data.get("username", ""))
    phone_raw = data.get("phone", "")
    phone_norm = normalize_phone(phone_raw)
    password = (data.get("password") or "").strip()

    # Basic validation
    if not USERNAME_RE.match(username):
        return jsonify(error="Username must be 3–24 chars (letters, numbers, underscore)."), 400
    if not phone_norm or not re.fullmatch(r"\+?[0-9]{7,20}", phone_norm):
        return jsonify(error="Enter a valid phone number including country code."), 400
    if len(password) < 8:
        return jsonify(error="Password must be at least 8 characters."), 400

    pw_hash = generate_password_hash(password, method="pbkdf2:sha256", salt_length=16)

    doc = {
        "username": username,           # stored lowercased
        "phone": phone_raw.strip(),     # original (for display)
        "phone_norm": phone_norm,       # normalized (for lookup/uniqueness)
        "password_hash": pw_hash,
        "role": "user",
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow(),
    }

    try:
        res = users.insert_one(doc)
    except DuplicateKeyError as e:
        msg = "Account already exists."
        if "uniq_username" in str(e) or "username" in str(e):
            msg = "Username already taken."
        elif "uniq_phone_norm" in str(e) or "phone_norm" in str(e):
            msg = "Phone number is already registered."
        return jsonify(error=msg), 409

    created = users.find_one({"_id": res.inserted_id})

    # ---- Welcome SMS (best-effort) ----
    sms_status = "skipped"
    msisdn = _msisdn_for_sms(created.get("phone", ""), created.get("phone_norm", ""))
    if msisdn:
        welcome = (
            f"Hi {created.get('username', 'driver')}! "
            "Welcome to TrafficWatch 🚦. Your account is ready—subscribe to routes and get real-time incident alerts."
        )
        sms_status = _send_sms(msisdn, welcome)

    return jsonify(message="Account created", sms=sms_status, user=public_user(created)), 201

# -------------------------
# POST /api/auth/signin  (username OR phone + password)
# -------------------------
@auth_bp.route("/signin", methods=["POST"])
def signin():
    data = request.get_json(silent=True) or {}
    username = normalize_username(data.get("username", ""))
    phone_norm = normalize_phone(data.get("phone", ""))
    password = (data.get("password") or "").strip()

    if not password:
        return jsonify(error="Password is required."), 400

    if phone_norm:
        q = {"phone_norm": phone_norm}
    elif username:
        q = {"username": username}
    else:
        return jsonify(error="Provide username or phone."), 400

    user = users.find_one(q)
    if not user or not check_password_hash(user.get("password_hash", ""), password):
        return jsonify(error="Invalid credentials."), 401

    return jsonify(message="Signed in", user=public_user(user)), 200

# -------------------------
# GET /api/auth/check (dev helper)
# -------------------------
@auth_bp.route("/check", methods=["GET"])
def check():
    uid = request.args.get("id")
    if not uid:
        return jsonify(error="id required"), 400
    try:
        doc = users.find_one({"_id": ObjectId(uid)})
    except Exception:
        return jsonify(error="invalid id"), 400
    if not doc:
        return jsonify(error="not found"), 404
    return jsonify(user=public_user(doc)), 200
