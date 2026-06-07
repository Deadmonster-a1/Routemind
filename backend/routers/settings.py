"""
Settings Router — System configuration management.

Endpoints:
  GET  /api/settings           — Get all system configuration
  POST /api/settings           — Save all system configuration
  GET  /api/settings/{key}     — Get a specific config key
  PUT  /api/settings/{key}     — Update a specific config key
"""

import logging
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Any

from db.database import supabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/settings", tags=["Settings"])


# ── Default config (used as fallback when Supabase is unavailable) ────────────

DEFAULT_CONFIG = {
    "risk_weights": {
        "weather": 0.28,
        "traffic": 0.22,
        "news": 0.15,
        "distance": 0.20,
        "duration": 0.15,
    },
    "thresholds": {
        "reroute_risk": 70,
        "min_confidence": 85,
    },
    "alert_rules": {
        "weather": True,
        "conflict": True,
        "traffic": True,
        "piracy": True,
    },
}


class ConfigUpdate(BaseModel):
    value: Any


# ── Get all settings ──────────────────────────────────────────────────────────

@router.get("")
async def get_all_settings():
    """Returns the full system configuration merged from Supabase (or defaults)."""
    if supabase is None:
        return {"config": DEFAULT_CONFIG, "source": "defaults"}

    try:
        result = supabase.table("system_config").select("key, value").execute()
        config = dict(DEFAULT_CONFIG)  # Start with defaults
        for row in (result.data or []):
            config[row["key"]] = row["value"]
        return {"config": config, "source": "supabase"}
    except Exception as e:
        logger.error(f"get_all_settings error: {e}")
        return {"config": DEFAULT_CONFIG, "source": "defaults", "error": str(e)}


# ── Save all settings ─────────────────────────────────────────────────────────

@router.post("")
async def save_all_settings(body: dict):
    """
    Upserts all provided config keys to Supabase.
    Body is a flat dict of {key: value} pairs.
    """
    if supabase is None:
        raise HTTPException(503, "Database not configured")

    allowed_keys = set(DEFAULT_CONFIG.keys())
    errors = []
    saved = []

    for key, value in body.items():
        if key not in allowed_keys:
            continue
        try:
            supabase.table("system_config") \
                .upsert({"key": key, "value": value}) \
                .execute()
            saved.append(key)
        except Exception as e:
            errors.append({"key": key, "error": str(e)})

    return {
        "status": "saved" if not errors else "partial",
        "saved": saved,
        "errors": errors,
    }


# ── Get specific setting ──────────────────────────────────────────────────────

@router.get("/{key}")
async def get_setting(key: str):
    if supabase is None:
        if key in DEFAULT_CONFIG:
            return {"key": key, "value": DEFAULT_CONFIG[key]}
        raise HTTPException(404, f"Config key '{key}' not found")

    try:
        result = supabase.table("system_config") \
            .select("key, value") \
            .eq("key", key) \
            .single() \
            .execute()

        if not result.data:
            # Return default if exists
            if key in DEFAULT_CONFIG:
                return {"key": key, "value": DEFAULT_CONFIG[key], "source": "default"}
            raise HTTPException(404, f"Config key '{key}' not found")

        return {"key": result.data["key"], "value": result.data["value"], "source": "supabase"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"get_setting error: {e}")
        if key in DEFAULT_CONFIG:
            return {"key": key, "value": DEFAULT_CONFIG[key], "source": "default"}
        raise HTTPException(500, str(e))


# ── Update specific setting ───────────────────────────────────────────────────

@router.put("/{key}")
async def update_setting(key: str, update: ConfigUpdate):
    allowed_keys = set(DEFAULT_CONFIG.keys())
    if key not in allowed_keys:
        raise HTTPException(400, f"Unknown config key '{key}'. Allowed: {allowed_keys}")

    if supabase is None:
        raise HTTPException(503, "Database not configured")

    try:
        supabase.table("system_config") \
            .upsert({"key": key, "value": update.value}) \
            .execute()
        return {"status": "updated", "key": key, "value": update.value}
    except Exception as e:
        logger.error(f"update_setting error: {e}")
        raise HTTPException(500, str(e))
