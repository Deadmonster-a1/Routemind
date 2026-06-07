"""
AI Chat Router — Natural language interface to RouteMind intelligence.

Endpoints:
  POST /api/chat   — Send a message, get a Gemini-powered response with fleet context
"""

import os
import json
import logging
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Optional

from db.database import supabase

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["AI Chat"])


# ── Request/Response models ───────────────────────────────────────────────────

class ChatMessage(BaseModel):
    message: str
    context: Optional[str] = None   # optional: "fleet" | "weather" | "analytics"


class ChatResponse(BaseModel):
    response: str
    source: str     # "gemini" | "fallback"
    context_used: bool


# ── Gemini client ─────────────────────────────────────────────────────────────

def _get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    from google import genai
    return genai.Client(api_key=api_key)


# ── Context builders ──────────────────────────────────────────────────────────

def _build_fleet_context() -> str:
    """Pulls recent vessel and prediction data to give Gemini real context."""
    if supabase is None:
        return "No live fleet data available."

    context_parts = []

    try:
        vessels = supabase.table("vessels") \
            .select("vessel, status, risk_score, origin, destination, eta, cargo") \
            .order("risk_score", desc=True) \
            .limit(5) \
            .execute()
        if vessels.data:
            lines = ["ACTIVE FLEET:"]
            for v in vessels.data:
                origin = v.get("origin", {})
                dest = v.get("destination", {})
                lines.append(
                    f"  - {v.get('vessel','Unknown')}: {origin.get('name','?')} → {dest.get('name','?')} | "
                    f"Status: {v.get('status','?')} | Risk: {v.get('risk_score',0)}/100 | ETA: {v.get('eta','?')}"
                )
            context_parts.append("\n".join(lines))
    except Exception as e:
        context_parts.append(f"Fleet data unavailable: {e}")

    try:
        recent = supabase.table("prediction_logs") \
            .select("route_id, risk_score, recommendation, reasoning, created_at") \
            .order("created_at", desc=True) \
            .limit(3) \
            .execute()
        if recent.data:
            lines = ["RECENT AI DECISIONS:"]
            for p in recent.data:
                lines.append(
                    f"  - Route {p.get('route_id','?')}: Risk {p.get('risk_score',0):.0%} | "
                    f"Action: {p.get('recommendation','?').upper()}"
                )
            context_parts.append("\n".join(lines))
    except Exception:
        pass

    try:
        alerts = supabase.table("alerts") \
            .select("type, severity, region, title") \
            .eq("acknowledged", False) \
            .order("created_at", desc=True) \
            .limit(5) \
            .execute()
        if alerts.data:
            lines = ["ACTIVE ALERTS:"]
            for a in alerts.data:
                lines.append(
                    f"  - [{a.get('severity','?').upper()}] {a.get('type','?').capitalize()} — "
                    f"{a.get('region','?')}: {a.get('title','?')}"
                )
            context_parts.append("\n".join(lines))
    except Exception:
        pass

    return "\n\n".join(context_parts) if context_parts else "No live data available."


SYSTEM_PROMPT = """You are RouteMind AI, an intelligent maritime logistics assistant. 
You help fleet operators make real-time decisions about vessel routing, risk assessment, and supply chain disruptions.

You have access to live fleet data, recent AI routing decisions, and active alerts.
Always be concise, professional, and action-oriented.
When discussing risk scores, explain them clearly (0-100 scale, higher = more dangerous).
If asked to recommend a route, explain the key risk factors: weather, traffic, geopolitical."""


# ── Chat endpoint ─────────────────────────────────────────────────────────────

@router.post("", response_model=ChatResponse)
async def chat(msg: ChatMessage):
    if not msg.message.strip():
        raise HTTPException(400, "Message cannot be empty")

    # Build fleet context
    fleet_context = _build_fleet_context()
    context_used = bool(fleet_context and "No live" not in fleet_context)

    # Gemini call
    gemini = _get_gemini_client()
    if not gemini:
        return ChatResponse(
            response=(
                "I'm unable to connect to the AI engine right now (no GEMINI_API_KEY configured). "
                "Please check your backend configuration."
            ),
            source="fallback",
            context_used=False,
        )

    full_prompt = f"""{SYSTEM_PROMPT}

LIVE FLEET CONTEXT:
{fleet_context}

USER QUESTION: {msg.message}

Respond in 2-4 sentences. Be specific and reference the actual fleet data when relevant."""

    try:
        from google import genai
        response = gemini.models.generate_content(
            model="gemini-2.5-flash",
            contents=full_prompt,
        )
        return ChatResponse(
            response=response.text.strip(),
            source="gemini",
            context_used=context_used,
        )
    except Exception as e:
        logger.error(f"Gemini chat error: {e}")
        return ChatResponse(
            response=(
                f"I encountered an issue processing your request. "
                f"The fleet data shows {fleet_context[:200] if fleet_context else 'no data available'}."
            ),
            source="fallback",
            context_used=context_used,
        )
