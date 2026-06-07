"""
Route Router — Vessel routing and fleet management.

Endpoints:
  POST /api/route/compute     — Compute a graph-based route between ports
  GET  /api/route/ports       — List known port nodes
  GET  /api/route/risk-zones  — Known maritime risk polygons
  GET  /api/route/fleet       — Full fleet state (vessels + agents + alerts + predictions)
"""

import logging
from fastapi import APIRouter
from typing import Optional
from pydantic import BaseModel

from graph.maritime_graph import find_route, list_ports
from db.database import supabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/route", tags=["routing"])


class RouteRequest(BaseModel):
    origin: str
    destination: str
    via: Optional[str] = None
    extra_risk: Optional[dict[str, float]] = None


@router.post("/compute")
async def compute_route(req: RouteRequest):
    result = find_route(req.origin, req.destination, req.extra_risk, req.via)
    return result


@router.get("/ports")
async def get_ports():
    return {"ports": list_ports()}


@router.get("/risk-zones")
async def get_risk_zones():
    return {"zones": [
        {"id": "storm-atl",    "label": "Category 5 Storm",              "severity": "critical", "coords": [[-45, 50], [-45, 60], [-15, 60], [-15, 50]], "color": "#3b82f6"},
        {"id": "piracy-gulf",  "label": "High Piracy – Gulf of Aden",    "severity": "high",     "coords": [[43, 10],  [43, 15],  [55, 15],  [55, 10]],  "color": "#ef4444"},
        {"id": "piracy-som",   "label": "Active Piracy – Somali Coast",  "severity": "high",     "coords": [[45, 5],   [45, 12],  [55, 12],  [55, 5]],   "color": "#ef4444"},
        {"id": "traffic-suez", "label": "Extreme Congestion – Suez",     "severity": "medium",   "coords": [[32, 29],  [32, 33],  [33, 33],  [33, 29]],  "color": "#f59e0b"},
        {"id": "storm-pac",    "label": "Typhoon Warning Zone",          "severity": "critical", "coords": [[120, 18], [120, 28], [140, 28], [140, 18]], "color": "#3b82f6"},
    ]}


# ── Agent definitions (static — these represent the AI pipeline nodes) ─────────

_AGENTS = [
    {"id": "wx-1",  "name": "NOAA Weather",  "type": "weather",  "status": "active", "confidence": 98, "lastUpdate": "just now", "contribution": 28},
    {"id": "tr-1",  "name": "AIS Traffic",   "type": "traffic",  "status": "active", "confidence": 95, "lastUpdate": "just now", "contribution": 22},
    {"id": "nw-1",  "name": "Geopolitical",  "type": "news",     "status": "active", "confidence": 89, "lastUpdate": "2m ago",   "contribution": 15},
    {"id": "rt-1",  "name": "Graph Router",  "type": "routing",  "status": "active", "confidence": 99, "lastUpdate": "just now", "contribution": 35},
]


@router.get("/fleet")
async def get_fleet():
    """
    Returns the live fleet state from Supabase:
    - vessels (from Supabase `vessels` table)
    - alerts  (active/unacknowledged from `alerts` table)
    - predictions (recent from `prediction_logs`)
    - agents  (static — represents the AI pipeline)

    Falls back to hardcoded data if Supabase is unavailable.
    """
    vessels = []
    alerts = []
    predictions = []

    if supabase is not None:
        # ── Fetch vessels ────────────────────────────────────────────────────
        try:
            v_result = supabase.table("vessels") \
                .select("*") \
                .order("risk_score", desc=True) \
                .execute()
            vessels = v_result.data or []
        except Exception as e:
            logger.error(f"Fleet: vessel fetch failed — {e}")

        # ── Fetch active alerts ──────────────────────────────────────────────
        try:
            a_result = supabase.table("alerts") \
                .select("*") \
                .eq("acknowledged", False) \
                .order("created_at", desc=True) \
                .limit(20) \
                .execute()
            raw_alerts = a_result.data or []
            # Normalize affected_routes
            for alert in raw_alerts:
                if isinstance(alert.get("affected_routes"), str):
                    import json
                    try:
                        alert["affected_routes"] = json.loads(alert["affected_routes"])
                    except Exception:
                        alert["affected_routes"] = []
            alerts = raw_alerts
        except Exception as e:
            logger.error(f"Fleet: alerts fetch failed — {e}")

        # ── Fetch recent predictions ─────────────────────────────────────────
        try:
            p_result = supabase.table("prediction_logs") \
                .select("id, route_id, risk_score, confidence, recommendation, created_at") \
                .order("created_at", desc=True) \
                .limit(10) \
                .execute()
            raw_predictions = p_result.data or []
            # Transform to frontend-expected format
            for pred in raw_predictions:
                pred["riskScore"] = round(pred.get("risk_score", 0) * 100)
                pred["routeId"] = pred.pop("route_id", None)
            predictions = raw_predictions
        except Exception as e:
            logger.error(f"Fleet: predictions fetch failed — {e}")

    # ── Hardcoded fallback vessels (when Supabase has no data yet) ───────────
    if not vessels:
        vessels = [
            {
                "id": "route-2", "vessel": "EVER GIVEN II", "status": "normal",
                "eta": "Oct 15", "cargo": "Electronics",
                "origin": {"name": "Shanghai, China", "lat": 31.23, "lng": 121.47},
                "destination": {"name": "Rotterdam, Netherlands", "lat": 51.92, "lng": 4.47},
                "waypoints": [
                    {"lat": 31.23, "lng": 121.47}, {"lat": 1.35, "lng": 103.81},
                    {"lat": 6.93, "lng": 79.84}, {"lat": 12.0, "lng": 50.0},
                    {"lat": 26.0, "lng": 55.0}, {"lat": 51.92, "lng": 4.47},
                ],
                "distanceTotal": 14000, "distanceCovered": 6400, "riskScore": 25, "name": "Asia-EU Priority",
            },
            {
                "id": "route-3", "vessel": "MSC OSCAR", "status": "normal",
                "eta": "Oct 12", "cargo": "Machinery",
                "origin": {"name": "New York, USA", "lat": 40.65, "lng": -74.04},
                "destination": {"name": "Southampton, UK", "lat": 50.88, "lng": -1.39},
                "waypoints": [
                    {"lat": 40.65, "lng": -74.04}, {"lat": 45.0, "lng": -40.0},
                    {"lat": 50.88, "lng": -1.39},
                ],
                "distanceTotal": 5500, "distanceCovered": 2200, "riskScore": 15, "name": "Transatlantic Fast",
            },
            {
                "id": "route-4", "vessel": "OOCL HONG KONG", "status": "normal",
                "eta": "Oct 18", "cargo": "Textiles",
                "origin": {"name": "Singapore", "lat": 1.35, "lng": 103.81},
                "destination": {"name": "Barcelona, Spain", "lat": 41.38, "lng": 2.17},
                "waypoints": [
                    {"lat": 1.35, "lng": 103.81}, {"lat": 12.0, "lng": 60.0},
                    {"lat": 31.2, "lng": 29.9}, {"lat": 41.38, "lng": 2.17},
                ],
                "distanceTotal": 9800, "distanceCovered": 4100, "riskScore": 20, "name": "Med Express",
            },
        ]
    else:
        # Normalize Supabase vessel format to match frontend expectations
        for v in vessels:
            # Frontend uses camelCase keys
            if "distance_total" in v:
                v["distanceTotal"] = v.pop("distance_total", 0)
            if "distance_covered" in v:
                v["distanceCovered"] = v.pop("distance_covered", 0)
            if "risk_score" in v:
                v["riskScore"] = v.pop("risk_score", 0)
            # Parse JSON fields if they came back as strings
            for field in ("origin", "destination", "waypoints"):
                if isinstance(v.get(field), str):
                    import json
                    try:
                        v[field] = json.loads(v[field])
                    except Exception:
                        pass

    return {
        "agents": _AGENTS,
        "routes": vessels,
        "alerts": alerts,
        "predictions": predictions,
    }
