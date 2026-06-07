"""
Vessels Router — Full CRUD for fleet management.

Endpoints:
  GET    /api/vessels          — List all vessels from Supabase
  GET    /api/vessels/{id}     — Get single vessel with latest optimization
  PATCH  /api/vessels/{id}     — Update vessel status/risk/position
  POST   /api/vessels/{id}/optimize — Trigger AI route optimization for a vessel
  GET    /api/route/fleet      — Legacy-compatible fleet summary (agents + vessels + alerts)
"""

import logging
import asyncio
import time
from fastapi import APIRouter, HTTPException
from typing import Optional

from db.database import supabase
from db.models import VesselUpdate, AlertCreate

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/vessels", tags=["Vessels"])


# ── Helper ────────────────────────────────────────────────────────────────────

def _get_vessels_from_supabase() -> list[dict]:
    """Fetch all vessels. Returns [] with a warning if Supabase is down."""
    if supabase is None:
        logger.warning("Supabase not configured — returning empty vessel list")
        return []
    try:
        result = supabase.table("vessels") \
            .select("*") \
            .order("risk_score", desc=True) \
            .execute()
        return result.data or []
    except Exception as e:
        logger.error(f"Failed to fetch vessels: {e}")
        return []


def _normalize_vessel(row: dict) -> dict:
    """Ensure origin/destination/waypoints are proper dicts (Supabase returns jsonb as dict already)."""
    for key in ("origin", "destination"):
        if isinstance(row.get(key), str):
            import json
            row[key] = json.loads(row[key])
    if isinstance(row.get("waypoints"), str):
        import json
        row["waypoints"] = json.loads(row["waypoints"])
    return row


# ── List all vessels ──────────────────────────────────────────────────────────

@router.get("")
async def list_vessels():
    vessels = _get_vessels_from_supabase()
    return {"vessels": [_normalize_vessel(v) for v in vessels]}


# ── Get single vessel ─────────────────────────────────────────────────────────

@router.get("/{vessel_id}")
async def get_vessel(vessel_id: str):
    if supabase is None:
        raise HTTPException(503, "Database not configured")
    try:
        result = supabase.table("vessels") \
            .select("*") \
            .eq("id", vessel_id) \
            .single() \
            .execute()
        if not result.data:
            raise HTTPException(404, f"Vessel {vessel_id} not found")

        vessel = _normalize_vessel(result.data)

        # Also fetch the latest prediction for this vessel
        pred_result = supabase.table("prediction_logs") \
            .select("risk_score,confidence,recommendation,reasoning,created_at") \
            .eq("route_id", vessel_id) \
            .order("created_at", desc=True) \
            .limit(1) \
            .execute()

        vessel["latest_prediction"] = pred_result.data[0] if pred_result.data else None
        return vessel
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"get_vessel error: {e}")
        raise HTTPException(500, str(e))


# ── Update vessel ─────────────────────────────────────────────────────────────

@router.patch("/{vessel_id}")
async def update_vessel(vessel_id: str, update: VesselUpdate):
    if supabase is None:
        raise HTTPException(503, "Database not configured")
    try:
        payload = {k: v for k, v in update.model_dump().items() if v is not None}
        if not payload:
            raise HTTPException(400, "No fields to update")

        result = supabase.table("vessels") \
            .update(payload) \
            .eq("id", vessel_id) \
            .execute()

        return {"status": "updated", "vessel_id": vessel_id, "changes": payload}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"update_vessel error: {e}")
        raise HTTPException(500, str(e))


# ── Trigger AI optimization for a specific vessel ────────────────────────────

@router.post("/{vessel_id}/optimize")
async def optimize_vessel(vessel_id: str):
    """
    Runs the full AI optimization pipeline for a specific vessel
    and saves the result to prediction_logs and updates vessel risk_score.
    """
    if supabase is None:
        raise HTTPException(503, "Database not configured")

    # Fetch vessel
    try:
        result = supabase.table("vessels") \
            .select("*") \
            .eq("id", vessel_id) \
            .single() \
            .execute()
        if not result.data:
            raise HTTPException(404, f"Vessel {vessel_id} not found")
        vessel = _normalize_vessel(result.data)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Failed to load vessel: {e}")

    origin = vessel["origin"]
    destination = vessel["destination"]

    # Import and run the optimization pipeline
    try:
        from routers.optimize import _run_pipeline
        start = time.time()
        pipeline_result = await _run_pipeline(
            source=[origin["lng"], origin["lat"]],
            destination=[destination["lng"], destination["lat"]],
        )
        elapsed = round(time.time() - start, 2)
    except Exception as e:
        logger.error(f"Optimization pipeline error for {vessel_id}: {e}")
        raise HTTPException(500, f"Optimization failed: {e}")

    best = pipeline_result.get("best_route", {})
    risk_scores = best.get("risk_scores", {})
    total_risk = risk_scores.get("total_risk", 0)
    risk_score_int = min(100, round(total_risk * 100))

    recommendation_str = (
        "reroute" if risk_score_int > 60
        else "delay" if risk_score_int > 35
        else "continue"
    )

    # Save prediction log
    try:
        log_entry = {
            "route_id": vessel_id,
            "risk_score": float(total_risk),
            "confidence": float(1 - total_risk),
            "recommendation": recommendation_str,
            "reasoning": pipeline_result.get("explanation", ""),
            "raw_data": {
                "best_route": best,
                "all_routes": pipeline_result.get("all_routes", []),
                "scores": pipeline_result.get("all_routes", []),
            },
            "alternative_route": None,
        }
        supabase.table("prediction_logs").insert(log_entry).execute()

        # Update vessel risk score
        supabase.table("vessels") \
            .update({"risk_score": risk_score_int, "status": recommendation_str if recommendation_str != "continue" else "normal"}) \
            .eq("id", vessel_id) \
            .execute()
    except Exception as e:
        logger.warning(f"Failed to persist optimization result: {e}")

    return {
        "status": "success",
        "vessel_id": vessel_id,
        "processing_time_seconds": elapsed,
        "risk_score": risk_score_int,
        "recommendation": recommendation_str,
        "explanation": pipeline_result.get("explanation", ""),
        "best_route": best,
        "all_routes": pipeline_result.get("all_routes", []),
        "monitor_reason": pipeline_result.get("monitor_reason", ""),
    }
