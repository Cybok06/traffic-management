# admin.py
import os
from datetime import datetime
from bson import ObjectId
from flask import (
    Blueprint, render_template, request, jsonify,
    session, redirect, url_for, current_app
)
from pymongo import DESCENDING
from db import db

admin_bp = Blueprint("admin", __name__)

users = db["users"]
inc    = db["incidents"]
subs   = db["incident_subscriptions"]  # optional (exists if you used subscriptions)

# ---- helpers ----
def _is_admin():
    return session.get("role") == "admin"

def _require_admin_json():
    if not _is_admin():
        return jsonify(error="forbidden"), 403

def _require_admin_page():
    if not _is_admin():
        return redirect(url_for("signin.signin_page"))

# ---- Page ----
@admin_bp.get("/admin")
def admin_page():
    if not _is_admin():
        return _require_admin_page()
    return render_template("admin.html")

# ---- Overview cards ----
@admin_bp.get("/api/admin/overview")
def overview():
    if not _is_admin():
        return _require_admin_json()

    total_users = users.count_documents({})
    total_inc   = inc.count_documents({})
    total_subs  = subs.count_documents({}) if "incident_subscriptions" in db.list_collection_names() else 0

    # latest (for a quick peek)
    latest_users = []
    for u in users.find({}, {"username": 1, "phone": 1, "role": 1, "created_at": 1}).sort("created_at", -1).limit(5):
        latest_users.append({
            "id": str(u["_id"]),
            "username": u.get("username"),
            "phone": u.get("phone"),
            "role": u.get("role", "user"),
            "created_at": u.get("created_at").isoformat()+"Z" if u.get("created_at") else None
        })

    latest_inc = []
    for d in inc.find({}, {"title":1,"kind":1,"city":1,"created_at":1}).sort("created_at",-1).limit(5):
        latest_inc.append({
            "id": str(d["_id"]),
            "title": d.get("title",""),
            "kind": d.get("kind","other"),
            "city": d.get("city",""),
            "created_at": d.get("created_at").isoformat()+"Z" if d.get("created_at") else None
        })

    return jsonify(
        users=total_users, incidents=total_inc, subscriptions=total_subs,
        latest_users=latest_users, latest_incidents=latest_inc
    )

# ---- Users list ----
@admin_bp.get("/api/admin/users")
def list_users():
    if not _is_admin():
        return _require_admin_json()

    q = (request.args.get("q") or "").strip()
    page = max(1, int(request.args.get("page", 1)))
    limit = max(1, min(int(request.args.get("limit", 12)), 100))

    filt = {}
    if q:
        filt["$or"] = [
            {"username": {"$regex": q, "$options": "i"}},
            {"phone": {"$regex": q, "$options": "i"}},
        ]

    cursor = (users.find(filt, {"username":1, "phone":1, "role":1, "created_at":1})
                    .sort("created_at", DESCENDING)
                    .skip((page-1)*limit)
                    .limit(limit))

    rows = []
    for u in cursor:
        rows.append({
            "id": str(u["_id"]),
            "username": u.get("username",""),
            "phone": u.get("phone",""),
            "role": u.get("role","user"),
            "created_at": u.get("created_at").isoformat()+"Z" if u.get("created_at") else None
        })

    total = users.count_documents(filt)
    return jsonify(
        items=rows, page=page, limit=limit, total=total,
        pages=(total + limit - 1) // limit
    )

# ---- Delete user ----
@admin_bp.delete("/api/admin/users/<uid>")
def delete_user(uid):
    if not _is_admin():
        return _require_admin_json()

    # Optional: prevent deleting yourself
    if session.get("uid") == uid:
        return jsonify(error="cannot delete yourself"), 400

    try:
        oid = ObjectId(uid)
    except Exception:
        return jsonify(error="invalid user id"), 400

    res = users.delete_one({"_id": oid})
    if res.deleted_count == 0:
        return jsonify(error="user not found"), 404

    # NOTE: If incidents are associated to a user_id (not in current schema),
    # you could also cascade-delete or anonymize them here.

    return jsonify(ok=True, message="User deleted")

# ---- Incidents list (admin) ----
@admin_bp.get("/api/admin/incidents")
def admin_list_incidents():
    if not _is_admin():
        return _require_admin_json()

    q = (request.args.get("q") or "").strip()
    kind = (request.args.get("kind") or "").strip().lower()
    city = (request.args.get("city") or "").strip()
    page = max(1, int(request.args.get("page", 1)))
    limit = max(1, min(int(request.args.get("limit", 12)), 100))

    filt = {}
    if q:
        filt["$or"] = [
            {"title": {"$regex": q, "$options": "i"}},
            {"note": {"$regex": q, "$options": "i"}},
            {"city": {"$regex": q, "$options": "i"}},
        ]
    if kind:
        filt["kind"] = kind
    if city:
        filt["city"] = {"$regex": city, "$options": "i"}

    cursor = (inc.find(filt)
                .sort("created_at", DESCENDING)
                .skip((page-1)*limit)
                .limit(limit))

    rows = []
    for d in cursor:
        lat = lng = None
        if isinstance(d.get("loc"), dict) and d["loc"].get("type") == "Point":
            coords = d["loc"].get("coordinates") or []
            if len(coords) == 2:
                lng, lat = coords
        rows.append({
            "id": str(d["_id"]),
            "title": d.get("title",""),
            "kind": d.get("kind","other"),
            "city": d.get("city",""),
            "note": d.get("note",""),
            "photo_url": d.get("photo_url",""),
            "created_at": d.get("created_at").isoformat()+"Z" if d.get("created_at") else None,
            "lat": lat, "lng": lng,
        })

    total = inc.count_documents(filt)
    return jsonify(
        items=rows, page=page, limit=limit, total=total,
        pages=(total + limit - 1) // limit
    )

# ---- Delete incident (also remove uploaded file if local) ----
@admin_bp.delete("/api/admin/incidents/<iid>")
def delete_incident(iid):
    if not _is_admin():
        return _require_admin_json()

    try:
        oid = ObjectId(iid)
    except Exception:
        return jsonify(error="invalid incident id"), 400

    doc = inc.find_one({"_id": oid})
    if not doc:
        return jsonify(error="incident not found"), 404

    # attempt to remove local uploaded file
    photo_url = doc.get("photo_url") or ""
    if photo_url.startswith("/uploads/"):
        uploads_dir = current_app.config.get("UPLOAD_FOLDER") or os.path.join(current_app.root_path, "uploads")
        local_name = photo_url.split("/uploads/", 1)[-1]
        local_path = os.path.join(uploads_dir, local_name)
        try:
            if os.path.isfile(local_path):
                os.remove(local_path)
        except Exception:
            pass  # best-effort

    inc.delete_one({"_id": oid})

    # Optional: clean related subscriptions
    if "incident_subscriptions" in db.list_collection_names():
        try:
            subs.delete_many({"incident_id": oid})
        except Exception:
            pass

    return jsonify(ok=True, message="Incident deleted")
