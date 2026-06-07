"""
Alerts Router — CRUD for maritime risk alerts.

Endpoints:
  GET    /api/alerts              — List all alerts (newest first, unacknowledged first)
  GET    /api/alerts/unread-count — Count of unacknowledged alerts
  POST   /api/alerts              — Create a new alert
  PATCH  /api/alerts/{id}/ack     — Acknowledge/dismiss an alert
  DELETE /api/alerts/{id}         — Delete an alert
"""

import logging
from fastapi import APIRouter, HTTPException
from db.database import supabase
from db.models import AlertCreate

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/alerts", tags=["Alerts"])


# ── List alerts ───────────────────────────────────────────────────────────────

@router.get("")
async def list_alerts(
    limit: int = 50,
    type: str = None,
    severity: str = None,
    acknowledged: bool = None,
):
    """
    Returns alerts ordered by: unacknowledged first, then newest first.
    Optional filters: type, severity, acknowledged.
    """
    if supabase is None:
        return {"alerts": [], "error": "Database not configured"}

    try:
        query = supabase.table("alerts").select("*")

        if type:
            query = query.eq("type", type)
        if severity:
            query = query.eq("severity", severity)
        if acknowledged is not None:
            query = query.eq("acknowledged", acknowledged)

        # Order: unacknowledged first, then by newest
        result = query.order("acknowledged", desc=False) \
                      .order("created_at", desc=True) \
                      .limit(limit) \
                      .execute()

        alerts = result.data or []

        # Parse affected_routes if it's a JSON string
        for alert in alerts:
            if isinstance(alert.get("affected_routes"), str):
                import json
                try:
                    alert["affected_routes"] = json.loads(alert["affected_routes"])
                except Exception:
                    alert["affected_routes"] = []

        return {"alerts": alerts, "total": len(alerts)}
    except Exception as e:
        logger.error(f"list_alerts error: {e}")
        return {"alerts": [], "error": str(e)}


# ── Unread count ──────────────────────────────────────────────────────────────

@router.get("/unread-count")
async def get_unread_count():
    if supabase is None:
        return {"count": 0}
    try:
        result = supabase.table("alerts") \
            .select("id", count="exact") \
            .eq("acknowledged", False) \
            .execute()
        return {"count": result.count or 0}
    except Exception as e:
        logger.error(f"unread_count error: {e}")
        return {"count": 0, "error": str(e)}


# ── Create alert ──────────────────────────────────────────────────────────────

@router.post("")
async def create_alert(alert: AlertCreate):
    if supabase is None:
        raise HTTPException(503, "Database not configured")

    # Validate type and severity
    valid_types = {"weather", "conflict", "traffic", "piracy", "system"}
    valid_severities = {"low", "medium", "high", "critical"}

    if alert.type not in valid_types:
        raise HTTPException(400, f"Invalid type. Must be one of: {valid_types}")
    if alert.severity not in valid_severities:
        raise HTTPException(400, f"Invalid severity. Must be one of: {valid_severities}")

    try:
        payload = {
            "type": alert.type,
            "severity": alert.severity,
            "region": alert.region,
            "title": alert.title,
            "description": alert.description,
            "affected_routes": alert.affected_routes,
            "acknowledged": False,
        }
        result = supabase.table("alerts").insert(payload).execute()
        return {"status": "created", "alert": result.data[0] if result.data else payload}
    except Exception as e:
        logger.error(f"create_alert error: {e}")
        raise HTTPException(500, str(e))


# ── Acknowledge alert ─────────────────────────────────────────────────────────

@router.patch("/{alert_id}/ack")
async def acknowledge_alert(alert_id: str):
    if supabase is None:
        raise HTTPException(503, "Database not configured")
    try:
        result = supabase.table("alerts") \
            .update({"acknowledged": True}) \
            .eq("id", alert_id) \
            .execute()

        if not result.data:
            raise HTTPException(404, f"Alert {alert_id} not found")

        return {"status": "acknowledged", "alert_id": alert_id}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"acknowledge_alert error: {e}")
        raise HTTPException(500, str(e))


# ── Delete alert ──────────────────────────────────────────────────────────────

@router.delete("/{alert_id}")
async def delete_alert(alert_id: str):
    if supabase is None:
        raise HTTPException(503, "Database not configured")
    try:
        supabase.table("alerts").delete().eq("id", alert_id).execute()
        return {"status": "deleted", "alert_id": alert_id}
    except Exception as e:
        logger.error(f"delete_alert error: {e}")
        raise HTTPException(500, str(e))
