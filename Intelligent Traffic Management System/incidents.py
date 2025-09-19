# incidents.py  (replace your file with this updated version or merge changes)
import os
import uuid
import requests
from urllib.parse import quote
from bson import ObjectId
from datetime import datetime
from flask import Blueprint, render_template, request, jsonify, current_app, session
from pymongo import DESCENDING, GEOSPHERE, ASCENDING
from werkzeug.utils import secure_filename
from db import db

incidents_bp = Blueprint("incidents", __name__)

inc = db["incidents"]
subs = db["incident_subscriptions"]  # NEW
users = db["users"]  # add this so we can lookup when needed


# --- Indexes (safe to call multiple times) ---
try:
    inc.create_index([("loc", GEOSPHERE)], name="loc_2dsphere")
except Exception:
    pass
try:
    inc.create_index([("created_at", DESCENDING)], name="created_at_desc")
except Exception:
    pass

# Subscriptions indexes (unique combos)
try:
    subs.create_index(
        [("incident_id", ASCENDING), ("msisdn", ASCENDING)],
        name="uniq_incident_msisdn",
        unique=True,
        partialFilterExpression={"incident_id": {"$exists": True}}
    )
except Exception:
    pass
try:
    subs.create_index(
        [("city_lc", ASCENDING), ("kind", ASCENDING), ("msisdn", ASCENDING)],
        name="uniq_city_kind_msisdn",
        unique=True,
        partialFilterExpression={"city_lc": {"$exists": True}}
    )
except Exception:
    pass

ALLOWED_KINDS = {"accident", "congestion", "roadworks", "floods", "robbery", "other"}
ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp"}

# ---------- Helpers (SMS + phone) ----------
def _msisdn_for_sms(raw: str) -> str | None:
    """
    Normalize to digits-only MSISDN (e.g., 233541234567).
    Accepts +233..., 054..., 233..., etc.
    """
    if not raw:
        return None
    s = raw.strip().replace(" ", "").replace("-", "")
    if s.startswith("+"):
        s = s[1:]
    if s.startswith("0") and len(s) == 10:
        s = "233" + s[1:]
    digits = "".join(ch for ch in s if ch.isdigit())
    if 10 <= len(digits) <= 15:
        return digits
    return None

def _send_sms(msisdn: str, message: str, *, sender: str = "TRAFFICWATCH") -> str:
    key = os.environ.get("ARKESEL_API_KEY")
    if not key:
        print("[SMS] Skipped (ARKESEL_API_KEY not set)")
        return "skipped"
    try:
        url = (
            "https://sms.arkesel.com/sms/api?action=send-sms"
            f"&api_key={key}"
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

# ---------- Page ----------
@incidents_bp.get("/incidents")
def incidents_page():
    return render_template("incidents.html")

# ---------- API: List ----------
@incidents_bp.get("/api/incidents")
def list_incidents():
    q = (request.args.get("q") or "").strip()
    kind = (request.args.get("kind") or "").strip().lower()
    city = (request.args.get("city") or "").strip()
    page = max(1, int(request.args.get("page", 1)))
    limit = max(1, min(int(request.args.get("limit", 12)), 50))

    filt = {}
    if kind and kind in ALLOWED_KINDS:
        filt["kind"] = kind
    if city:
        filt["city"] = {"$regex": city, "$options": "i"}
    if q:
        filt["$or"] = [
            {"title": {"$regex": q, "$options": "i"}},
            {"note": {"$regex": q, "$options": "i"}},
            {"city": {"$regex": q, "$options": "i"}},
        ]

    cursor = (
        inc.find(filt)
           .sort("created_at", -1)
           .skip((page - 1) * limit)
           .limit(limit)
    )
    rows = []
    for d in cursor:
        lat = lng = None
        if isinstance(d.get("loc"), dict) and d["loc"].get("type") == "Point":
            coords = d["loc"].get("coordinates") or []
            if len(coords) == 2:
                lng, lat = coords
        rows.append({
            "id": str(d["_id"]),
            "title": d.get("title") or "",
            "kind": d.get("kind") or "other",
            "city": d.get("city") or "",
            "note": d.get("note") or "",
            "photo_url": d.get("photo_url") or "",
            "created_at": d.get("created_at").isoformat() + "Z" if d.get("created_at") else None,
            "lat": lat, "lng": lng,
        })

    total = inc.count_documents(filt)
    return jsonify(
        items=rows, page=page, limit=limit, total=total,
        pages=(total + limit - 1) // limit
    )

# ---------- API: Create (multipart or JSON) ----------
@incidents_bp.post("/api/incidents")
def create_incident():
    """
    Accepts multipart/form-data or JSON:
      title (required)
      kind  (accident|congestion|roadworks|floods|robbery|other)
      note, city (optional)
      lat, lng (required floats)
      weight (optional 0..1)
      photo (optional file) -> saved to /uploads
    """
    data = request.form if request.form else (request.get_json(silent=True) or {})

    title = (data.get("title") or "").strip()
    kind = (data.get("kind") or "other").strip().lower()
    note = (data.get("note") or "").strip()
    city = (data.get("city") or "").strip()
    city_lc = city.lower()

    # coords
    try:
        lat = float(data.get("lat"))
        lng = float(data.get("lng"))
    except (TypeError, ValueError):
        return jsonify(error="lat and lng are required and must be numbers"), 400

    if not title:
        return jsonify(error="Title is required."), 400
    if kind not in ALLOWED_KINDS:
        kind = "other"

    # weight
    try:
        weight = float(data.get("weight", 0.7))
    except (TypeError, ValueError):
        weight = 0.7
    weight = max(0.1, min(weight, 1.0))

    # Optional file upload
    photo_url = ""
    if "photo" in request.files:
        f = request.files["photo"]
        if f and f.filename:
            filename = secure_filename(f.filename)
            ext = os.path.splitext(filename)[1].lower()
            if ext not in ALLOWED_EXTS:
                return jsonify(error="Unsupported image type"), 400
            upload_dir = current_app.config.get("UPLOAD_FOLDER") or os.path.join(current_app.root_path, "uploads")
            os.makedirs(upload_dir, exist_ok=True)
            unique = f"{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex}{ext}"
            save_path = os.path.join(upload_dir, unique)
            f.save(save_path)
            photo_url = f"/uploads/{unique}"

    doc = {
        "title": title,
        "kind": kind,
        "note": note,
        "city": city,
        "photo_url": photo_url,
        "loc": {"type": "Point", "coordinates": [lng, lat]},  # [lng, lat]
        "weight": weight,
        "created_at": datetime.utcnow(),
    }

    res = inc.insert_one(doc)
    new_id = res.inserted_id

    # --- Notify subscribers of this city/kind (new incident) ---
    if city_lc:
        for s in subs.find({"city_lc": city_lc, "kind": kind}, {"msisdn": 1}):
            _send_sms(
                s["msisdn"],
                f"New {kind.title()} in {city}: {title}"
            )
        # also notify "all kinds" for that city if you want (uncomment):
        # for s in subs.find({"city_lc": city_lc, "kind": None}, {"msisdn": 1}):
        #     _send_sms(s["msisdn"], f"New incident in {city}: {title}")

    # (Very rare) If there were per-incident subscribers already, notify them too:
    for s in subs.find({"incident_id": new_id}, {"msisdn": 1}):
        _send_sms(s["msisdn"], f"Update: '{title}' has been posted.")

    return jsonify(id=str(new_id), message="Incident posted"), 201

# ---------- API: Subscribe to a specific incident ----------
@incidents_bp.post("/api/incidents/<iid>/subscribe")
def subscribe_incident(iid):
    data = request.get_json(silent=True) or {}

    # NEW: pull from JSON → header → session(phone) → session(phone_norm) → DB lookup by session uid
    raw_phone = (data.get("phone") or
                 request.headers.get("X-User-Phone") or
                 session.get("phone") or
                 session.get("phone_norm") or "").strip()

    if not raw_phone and session.get("uid"):
        u = users.find_one({"_id": ObjectId(session["uid"])}, {"phone": 1, "phone_norm": 1})
        if u:
            raw_phone = (u.get("phone") or u.get("phone_norm") or "").strip()

    if not raw_phone:
        return jsonify(error="phone is required"), 400

    msisdn = _msisdn_for_sms(raw_phone)
    if not msisdn:
        return jsonify(error="invalid phone"), 400

    try:
        oid = ObjectId(iid)
    except Exception:
        return jsonify(error="invalid incident id"), 400

    d = inc.find_one({"_id": oid})
    if not d:
        return jsonify(error="incident not found"), 404

    city_lc = (d.get("city") or "").strip().lower()
    kind = (d.get("kind") or "other").lower()
    now = datetime.utcnow()

    subs.update_one(
        {"incident_id": oid, "msisdn": msisdn},
        {"$setOnInsert": {"created_at": now}, "$set": {"updated_at": now}},
        upsert=True
    )

    if city_lc:
        subs.update_one(
            {"city_lc": city_lc, "kind": kind, "msisdn": msisdn},
            {"$setOnInsert": {"created_at": now}, "$set": {"updated_at": now}},
            upsert=True
        )

    title = d.get("title") or "incident"
    sms_status = _send_sms(msisdn, f"Subscribed to '{title}' alerts in TrafficWatch.")
    return jsonify(ok=True, sms=sms_status), 200
