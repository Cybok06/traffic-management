# user_dashboard.py
import math
from datetime import datetime, timedelta
from flask import Blueprint, render_template, request, jsonify
from pymongo import GEOSPHERE, DESCENDING
from db import db

dashboard_bp = Blueprint("dashboard", __name__)

# Mongo collection
incidents = db["incidents"]

# -------------------------
# Indexes for performance & hygiene
# -------------------------
def ensure_incident_indexes():
    try:
        # Geospatial queries for /near
        incidents.create_index([("loc", GEOSPHERE)], name="loc_2dsphere")
    except Exception:
        pass
    try:
        # Fast "trending" sort
        incidents.create_index([("created_at", DESCENDING)], name="created_at_desc")
    except Exception:
        pass
    try:
        # Optional: auto-expire incidents after 48h (tweak as needed)
        incidents.create_index("created_at", expireAfterSeconds=172800, name="ttl_incidents_48h")
    except Exception:
        pass

ensure_incident_indexes()

# -------------------------
# Page route
# -------------------------
@dashboard_bp.route("/dashboard")
def dashboard_page():
    # Make sure templates/user_dashboard.html exists (the satellite-ready version you added)
    return render_template("user_dashboard.html")

# -------------------------
# Helpers
# -------------------------
def _human_ago(dt: datetime | None) -> str:
    if not dt:
        return ""
    delta = datetime.utcnow() - dt
    s = int(delta.total_seconds())
    if s < 60: return f"{s}s"
    m = s // 60
    if m < 60: return f"{m} min"
    h = m // 60
    if h < 24: return f"{h} hr"
    d = h // 24
    return f"{d} d"

def _demo_points(lat: float, lng: float):
    import random
    j = lambda n: (random.random() - 0.5) * n
    return [
        {"lat": lat + j(0.02), "lng": lng + j(0.02), "w": 0.9},
        {"lat": lat + j(0.02), "lng": lng + j(0.02), "w": 0.7},
        {"lat": lat + j(0.02), "lng": lng + j(0.02), "w": 0.6},
        {"lat": lat + j(0.02), "lng": lng + j(0.02), "w": 0.5},
    ]

# -------------------------
# API: Trending incidents
# -------------------------
@dashboard_bp.route("/api/incidents/trending")
def api_trending_incidents():
    limit = max(1, min(int(request.args.get("limit", 10)), 50))
    fields = {"_id": 0, "title": 1, "kind": 1, "city": 1, "loc": 1, "created_at": 1, "note": 1}

    rows = []
    try:
        cur = incidents.find({}, fields).sort("created_at", -1).limit(limit)
        for doc in cur:
            lat = lng = None
            if isinstance(doc.get("loc"), dict) and doc["loc"].get("type") == "Point":
                coords = doc["loc"].get("coordinates") or []
                if len(coords) == 2:
                    lng, lat = coords
            rows.append({
                "kind": doc.get("kind") or "info",
                "title": doc.get("title") or "—",
                "city": doc.get("city") or "",
                "note": doc.get("note") or "",
                "lat": lat, "lng": lng,
                "ago": _human_ago(doc.get("created_at")),
            })
    except Exception:
        rows = []

    # Graceful demo fallback if no data yet
    if not rows:
        rows = [
            {"kind":"congestion","title":"Heavy traffic @ Circle Interchange","city":"Accra","ago":"5 min","lat":5.6039,"lng":-0.1876,"note":"Avg speed ~12 km/h"},
            {"kind":"roadworks","title":"Lane closure on Spintex Rd (near KFC)","city":"Accra","ago":"12 min","lat":5.6249,"lng":-0.1011,"note":"Left lane closed till 5 pm"},
            {"kind":"floods","title":"Pooled water @ Kaneshie First Light","city":"Accra","ago":"25 min","lat":5.5938,"lng":-0.2531,"note":"Small cars take caution"},
        ]

    return jsonify(incidents=rows)

# -------------------------
# API: Nearby incident points (for heatmap)
# -------------------------
@dashboard_bp.route("/api/incidents/near")
def api_incidents_near():
    # Query params
    try:
        lat = float(request.args.get("lat", "nan"))
        lng = float(request.args.get("lng", "nan"))
    except ValueError:
        return jsonify(error="lat/lng must be numbers"), 400

    if math.isnan(lat) or math.isnan(lng):
        return jsonify(error="lat and lng are required"), 400

    try:
        radius = int(request.args.get("radius", 5000))  # meters
        radius = max(100, min(radius, 30000))
    except ValueError:
        radius = 5000

    # Geospatial query (requires 2dsphere index and Point geometry)
    points = []
    try:
        q = {
            "loc": {
                "$near": {
                    "$geometry": {"type": "Point", "coordinates": [lng, lat]},
                    "$maxDistance": radius
                }
            }
        }
        cur = incidents.find(q, {"_id": 0, "loc": 1, "weight": 1}).limit(400)
        for d in cur:
            coords = (d.get("loc") or {}).get("coordinates") or []
            if len(coords) == 2:
                points.append({"lat": coords[1], "lng": coords[0], "w": d.get("weight", 0.6)})
    except Exception:
        points = []

    # Demo fallback if DB empty / no matches
    if not points:
        points = _demo_points(lat, lng)

    return jsonify(points=points)
