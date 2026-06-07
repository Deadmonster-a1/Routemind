"""
Optimize Route Router — POST /optimize-route  &  POST /optimize-route/stream

Full route optimization pipeline:
  1. Fetch candidate routes (Mapbox Directions API with fallback)
  2. Run Weather, Traffic, and Geopolitical agents in parallel for each candidate
  3. Aggregate weighted risk scores
  4. Select best route (lowest total risk)
  5. Apply reroute loop if best route risk > threshold (max 2 iterations)
  6. Generate Gemini LLM explanation of the decision
  7. Persist decision to Supabase prediction_logs

Streaming mode: emits SSE events (status / routes_generated / scores / decision / result / error)
"""

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
import logging
import time
import json
import asyncio
import os
import httpx
import math
from typing import Optional

from db.database import supabase

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Route Optimization"])

# ── Config ────────────────────────────────────────────────────────────────────

REROUTE_RISK_THRESHOLD = 0.70   # Total risk above this triggers a reroute attempt
MAX_REROUTE_ITERATIONS = 2      # Maximum times the pipeline will re-run
GEMINI_MODEL = "gemini-2.5-flash"

# Risk weights (loaded from system_config if available, otherwise use defaults)
DEFAULT_WEIGHTS = {
    "weather":  0.28,
    "traffic":  0.22,
    "news":     0.15,
    "distance": 0.20,
    "duration": 0.15,
}


# ── Request model ─────────────────────────────────────────────────────────────

class OptimizeRouteRequest(BaseModel):
    source: list[float] = Field(..., min_length=2, max_length=2)
    destination: list[float] = Field(..., min_length=2, max_length=2)


# ── Gemini client ─────────────────────────────────────────────────────────────

def _get_gemini():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    try:
        from google import genai
        return genai.Client(api_key=api_key)
    except Exception as e:
        logger.warning(f"Could not initialise Gemini client: {e}")
        return None


# ── Utility ───────────────────────────────────────────────────────────────────

def _haversine_km(lon1, lat1, lon2, lat2) -> float:
    R = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return R * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _midpoint(coords: list) -> dict:
    if not coords:
        return {"lon": 0, "lat": 0}
    mid = coords[len(coords) // 2]
    return {"lon": mid[0], "lat": mid[1]}


# ── Route Generation ──────────────────────────────────────────────────────────

def _make_fallback_routes(source: list[float], destination: list[float]) -> list[dict]:
    dist = _haversine_km(source[0], source[1], destination[0], destination[1])
    duration = round(dist / 80, 2)
    mx = (source[0] + destination[0]) / 2
    my = (source[1] + destination[1]) / 2

    variants = [
        (0,  0,  "candidate-1", 1.00),
        (2,  2,  "candidate-2", 1.08),
        (-2, -1, "candidate-3", 1.15),
    ]
    routes = []
    for dx, dy, rid, mult in variants:
        via = [mx + dx, my + dy]
        route_dist = round(dist * mult, 2)
        route_dur  = round(duration * mult, 2)
        coords = [source, via, destination]
        routes.append({
            "route_id": rid,
            "distance_km": route_dist,
            "duration_hours": route_dur,
            "cost_estimate": round(route_dist * 0.15 + route_dur * 25, 2),
            "geometry": {"type": "LineString", "coordinates": coords},
            "midpoint": {"lon": via[0], "lat": via[1]},
            "waypoints": [{"lon": c[0], "lat": c[1]} for c in coords],
            "source": {"lon": source[0], "lat": source[1]},
            "destination": {"lon": destination[0], "lat": destination[1]},
        })
    return routes


async def _fetch_mapbox_routes(source: list[float], destination: list[float]) -> list[dict]:
    token = os.environ.get("MAPBOX_TOKEN", "")
    if not token:
        logger.warning("MAPBOX_TOKEN not set — using fallback routes")
        return _make_fallback_routes(source, destination)

    url = (
        f"https://api.mapbox.com/directions/v5/mapbox/driving/"
        f"{source[0]},{source[1]};{destination[0]},{destination[1]}"
        f"?access_token={token}&alternatives=true&geometries=geojson&overview=full&steps=false"
    )
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                return _make_fallback_routes(source, destination)
            data = resp.json()
            mapbox_routes = data.get("routes", [])
            if not mapbox_routes:
                return _make_fallback_routes(source, destination)

            candidates = []
            for i, r in enumerate(mapbox_routes[:3]):
                dist = round(r["distance"] / 1000, 2)
                dur  = round(r["duration"] / 3600, 2)
                geom = r.get("geometry", {})
                coords = geom.get("coordinates", [])
                step = max(1, len(coords) // 10)
                waypoints = [{"lon": c[0], "lat": c[1]} for c in coords[::step]]
                if coords:
                    waypoints[0] = {"lon": coords[0][0], "lat": coords[0][1]}
                    if waypoints[-1] != {"lon": coords[-1][0], "lat": coords[-1][1]}:
                        waypoints.append({"lon": coords[-1][0], "lat": coords[-1][1]})
                candidates.append({
                    "route_id": f"candidate-{i+1}",
                    "distance_km": dist,
                    "duration_hours": dur,
                    "cost_estimate": round(dist * 0.15 + dur * 25, 2),
                    "geometry": geom,
                    "midpoint": _midpoint(coords),
                    "waypoints": waypoints,
                    "source": {"lon": source[0], "lat": source[1]},
                    "destination": {"lon": destination[0], "lat": destination[1]},
                })
            return candidates
    except Exception as e:
        logger.error(f"Mapbox error: {e}")
        return _make_fallback_routes(source, destination)


# ── Risk Agents ───────────────────────────────────────────────────────────────

async def _weather_risk(lat: float, lon: float) -> dict:
    try:
        url = (
            f"https://marine-api.open-meteo.com/v1/marine"
            f"?latitude={lat}&longitude={lon}"
            f"&hourly=wave_height,wind_speed_10m&forecast_days=1"
        )
        async with httpx.AsyncClient(timeout=8.0) as client:
            resp = await client.get(url)
            if resp.status_code == 200:
                hourly = resp.json().get("hourly", {})
                wave = (hourly.get("wave_height", [0]) or [0])[0] or 0
                wind = (hourly.get("wind_speed_10m", [0]) or [0])[0] or 0
                risk = min(1.0, (wave / 10.0) * 0.5 + (wind / 30.0) * 0.5)
                return {
                    "risk_score": round(risk, 3),
                    "wave_height": round(float(wave), 1),
                    "wind_speed":  round(float(wind), 1),
                    "summary": f"Wave {wave:.1f}m, Wind {wind:.1f} m/s",
                }
    except Exception as e:
        logger.warning(f"Weather agent error: {e}")
    return {"risk_score": 0.15, "summary": "Weather data unavailable — using moderate estimate"}


async def _traffic_risk(lat: float, lon: float) -> dict:
    HOTSPOTS = [
        (32.35, 30.70, "Suez Canal",         0.70),
        (103.82, 1.35, "Strait of Malacca",  0.60),
        (-1.5,  51.0,  "English Channel",    0.50),
        (-79.9,  9.0,  "Panama Canal",       0.65),
        (56.0,  27.0,  "Strait of Hormuz",   0.75),
        (114.5,  1.3,  "Singapore Strait",   0.55),
    ]
    min_risk = 0.05
    closest = "Open ocean — minimal traffic"
    for h_lon, h_lat, name, risk in HOTSPOTS:
        d = _haversine_km(lon, lat, h_lon, h_lat)
        if d < 250:
            zone_risk = risk * (1 - d / 250)
            if zone_risk > min_risk:
                min_risk = zone_risk
                closest = name
    return {
        "risk_score": round(min(min_risk, 1.0), 3),
        "summary": f"Nearest hotspot: {closest}",
        "congestion_score": round(min_risk * 100),
    }


async def _news_risk(lat: float, lon: float) -> dict:
    """Use the upgraded news agent with deterministic geographic fallback."""
    try:
        from agents.news import scout_maritime_news
        result = await scout_maritime_news(
            region=f"lat={lat:.2f}, lon={lon:.2f}",
            lat=lat,
            lon=lon,
        )
        # Normalize to risk_score field
        if "risk_score" not in result:
            sentiment = result.get("local_sentiment_score", 0)
            result["risk_score"] = round(max(0.0, min(1.0, (-sentiment + 1) / 2 * 0.5)), 3)
        return result
    except Exception as e:
        logger.warning(f"News agent error: {e}")
        return {"risk_score": 0.05, "summary": "Geopolitical data unavailable"}


# ── Load weights from Supabase settings ──────────────────────────────────────

def _get_weights() -> dict:
    """Load risk weights from system_config table, fall back to defaults."""
    if supabase is None:
        return DEFAULT_WEIGHTS
    try:
        result = supabase.table("system_config") \
            .select("value") \
            .eq("key", "risk_weights") \
            .single() \
            .execute()
        if result.data:
            return result.data["value"]
    except Exception:
        pass
    return DEFAULT_WEIGHTS


# ── Risk Aggregation ──────────────────────────────────────────────────────────

def _aggregate_and_decide(
    candidates: list[dict],
    weather_risks: list[dict],
    traffic_risks: list[dict],
    news_risks: list[dict],
    weights: dict,
) -> tuple[list[dict], str]:
    W = weights
    max_dist = max((r["distance_km"] for r in candidates), default=1) or 1
    max_dur  = max((r["duration_hours"] for r in candidates), default=1) or 1

    scores = []
    for i, route in enumerate(candidates):
        rid = route["route_id"]
        wx = weather_risks[i] if i < len(weather_risks) else {"risk_score": 0.15}
        tr = traffic_risks[i] if i < len(traffic_risks) else {"risk_score": 0.10}
        nr = news_risks[i]    if i < len(news_risks)    else {"risk_score": 0.05}

        dist_score = route["distance_km"] / max_dist
        dur_score  = route["duration_hours"] / max_dur
        total = (
            W.get("distance", 0.20) * dist_score +
            W.get("duration", 0.15) * dur_score  +
            W.get("weather",  0.28) * wx.get("risk_score", 0) +
            W.get("traffic",  0.22) * tr.get("risk_score", 0) +
            W.get("news",     0.15) * nr.get("risk_score", 0)
        )
        scores.append({
            "route_id":      rid,
            "distance_score": round(dist_score, 3),
            "duration_score":  round(dur_score, 3),
            "weather_risk":    round(wx.get("risk_score", 0), 3),
            "traffic_risk":    round(tr.get("risk_score", 0), 3),
            "news_risk":       round(nr.get("risk_score", 0), 3),
            "total_risk":      round(total, 3),
            "distance_km":     route["distance_km"],
            "duration_hours":  route["duration_hours"],
            "cost_estimate":   route["cost_estimate"],
            "weather_summary": wx.get("summary", ""),
            "traffic_summary": tr.get("summary", ""),
            "news_summary":    nr.get("summary", ""),
        })

    best = min(scores, key=lambda s: s["total_risk"])
    return scores, best["route_id"]


# ── Gemini Explanation ────────────────────────────────────────────────────────

async def _gemini_explanation(best_route: dict, all_scores: list[dict], n_candidates: int) -> str:
    gemini = _get_gemini()
    if not gemini:
        return _template_explanation(best_route, all_scores, n_candidates)

    best_score = next((s for s in all_scores if s["route_id"] == best_route.get("route_id")), {})
    prompt = f"""You are RouteMind AI, a maritime route optimization assistant.
Explain why this route was selected, in 2-3 sentences for a fleet operator.

SELECTED ROUTE:
- ID: {best_route.get('route_id', '').replace('candidate-', 'Route ')}
- Distance: {best_route.get('distance_km')} km
- Duration: {best_route.get('duration_hours')} hrs
- Cost Estimate: ${best_route.get('cost_estimate')}

RISK SCORES:
- Weather Risk: {best_score.get('weather_risk', 0):.0%} — {best_score.get('weather_summary', '')}
- Traffic Risk: {best_score.get('traffic_risk', 0):.0%} — {best_score.get('traffic_summary', '')}
- Geopolitical Risk: {best_score.get('news_risk', 0):.0%} — {best_score.get('news_summary', '')}
- Total Combined Risk: {best_score.get('total_risk', 0):.0%}

ALTERNATIVES EVALUATED: {n_candidates} total candidates

Write a clear, confident 2-3 sentence explanation. Mention the key risk differentiator.
Return ONLY the explanation text."""

    try:
        response = gemini.models.generate_content(model=GEMINI_MODEL, contents=prompt)
        return response.text.strip()
    except Exception as e:
        logger.error(f"Gemini explanation error: {e}")
        return _template_explanation(best_route, all_scores, n_candidates)


def _template_explanation(best_route: dict, scores: list[dict], n: int) -> str:
    rid = (best_route.get("route_id") or "Route 1").replace("candidate-", "Route ")
    dist = best_route.get("distance_km", 0)
    dur = best_route.get("duration_hours", 0)
    best_score = next((s for s in scores if s["route_id"] == best_route.get("route_id")), {})
    wx_pct = round((1 - best_score.get("weather_risk", 0)) * 100)
    nr_pct = round((1 - best_score.get("news_risk", 0)) * 100)
    return (
        f"{rid} selected from {n} candidates as the optimal maritime path "
        f"({dist:.0f} km, ~{dur:.1f}h). "
        f"Weather safety: {wx_pct}% · Geopolitical safety: {nr_pct}%. "
        f"This route achieves the best balance of transit efficiency and current real-world risk."
    )


# ── Monitor / Reroute Evaluation ──────────────────────────────────────────────

async def _evaluate_reroute(best_route: dict, best_score: dict, iteration: int) -> tuple[bool, str]:
    """Returns (needs_reroute, reason)."""
    if iteration >= MAX_REROUTE_ITERATIONS:
        return False, "Maximum optimization iterations reached. Using best available route."

    total_risk = best_score.get("total_risk", 0)

    if total_risk > REROUTE_RISK_THRESHOLD:
        return True, f"Total risk {total_risk:.0%} exceeds safety threshold ({REROUTE_RISK_THRESHOLD:.0%}). Searching for safer alternatives."
    if total_risk > 0.55:
        # Borderline — use Gemini if available
        gemini = _get_gemini()
        if gemini:
            try:
                prompt = f"""Route safety evaluation:
- Route: {best_route.get('route_id')}
- Total Risk: {total_risk:.0%}
- Weather: {best_score.get('weather_risk', 0):.0%}
- Traffic: {best_score.get('traffic_risk', 0):.0%}
- Geopolitical: {best_score.get('news_risk', 0):.0%}

Should we attempt to find a safer alternative? Answer with JSON: {{"needs_reroute": bool, "reason": "string"}}"""
                response = gemini.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=prompt,
                    config=__import__("google.genai", fromlist=["types"]).types.GenerateContentConfig(
                        response_mime_type="application/json"
                    ),
                )
                result = json.loads(response.text)
                return bool(result.get("needs_reroute", False)), result.get("reason", "")
            except Exception as e:
                logger.warning(f"Reroute evaluation Gemini error: {e}")

    return False, f"Risk level {total_risk:.0%} is within acceptable bounds."


# ── Core Pipeline ─────────────────────────────────────────────────────────────

async def _run_pipeline(
    source: list[float],
    destination: list[float],
    emit=None,
) -> dict:
    start = time.time()

    async def _emit(event: str, data: dict):
        if emit:
            try:
                await emit(event, data)
            except Exception:
                pass

    weights = _get_weights()
    iteration = 0
    final_result = None

    await _emit("status", {"step": "start", "message": "Initializing AI route analysis…"})

    while iteration < MAX_REROUTE_ITERATIONS:
        iteration += 1

        # ── Step 1: Generate candidate routes ────────────────────────────────
        await _emit("status", {
            "step": "generate_routes",
            "message": f"Fetching candidate routes from Mapbox… (iteration {iteration})",
        })
        candidates = await _fetch_mapbox_routes(source, destination)
        logger.info(f"[Iter {iteration}] Generated {len(candidates)} candidate routes")

        await _emit("routes_generated", {
            "step": "routes_generated",
            "message": f"{len(candidates)} candidate route(s) ready for analysis",
            "routes": [
                {
                    "route_id": r["route_id"],
                    "distance_km": r["distance_km"],
                    "duration_hours": r["duration_hours"],
                    "geometry": r["geometry"],
                    "waypoints": r["waypoints"],
                }
                for r in candidates
            ],
        })

        # ── Step 2: Run all agents in parallel ───────────────────────────────
        await _emit("status", {
            "step": "agents",
            "message": "Weather · Traffic · Geopolitical agents running in parallel…",
        })

        all_results = await asyncio.gather(*[
            asyncio.gather(
                _weather_risk(r["midpoint"]["lat"], r["midpoint"]["lon"]),
                _traffic_risk(r["midpoint"]["lat"], r["midpoint"]["lon"]),
                _news_risk(r["midpoint"]["lat"], r["midpoint"]["lon"]),
            )
            for r in candidates
        ])

        weather_risks = [r[0] for r in all_results]
        traffic_risks = [r[1] for r in all_results]
        news_risks    = [r[2] for r in all_results]

        await _emit("status", {"step": "agents_done", "message": "All agents completed. Aggregating risk scores…"})

        # ── Step 3: Score and decide ─────────────────────────────────────────
        scores, best_route_id = _aggregate_and_decide(
            candidates, weather_risks, traffic_risks, news_risks, weights
        )
        best_route = next((r for r in candidates if r["route_id"] == best_route_id), candidates[0])
        best_score = next((s for s in scores if s["route_id"] == best_route_id), {})

        await _emit("scores", {
            "step": "scores",
            "message": f"Risk scores aggregated across {len(candidates)} routes",
            "scores": scores,
        })

        await _emit("decision", {
            "step": "decision",
            "message": f"Best route: {best_route_id.replace('candidate-', 'Route ')} (risk: {best_score.get('total_risk', 0):.0%})",
            "best_route_id": best_route_id,
            "risk_scores": {
                "weather_risk": best_score.get("weather_risk", 0),
                "traffic_risk": best_score.get("traffic_risk", 0),
                "news_risk":    best_score.get("news_risk", 0),
                "total_risk":   best_score.get("total_risk", 0),
            },
        })

        # ── Step 4: Monitor — check if reroute needed ────────────────────────
        needs_reroute, monitor_reason = await _evaluate_reroute(best_route, best_score, iteration)

        if needs_reroute:
            await _emit("status", {
                "step": "rerouting",
                "message": f"⚠ Rerouting triggered: {monitor_reason}",
                "iteration": iteration,
            })
            # On reroute, adjust weights to penalize the current best route's weak points
            if best_score.get("weather_risk", 0) > 0.5:
                weights = {**weights, "weather": min(weights.get("weather", 0.28) + 0.05, 0.45)}
            if best_score.get("news_risk", 0) > 0.5:
                weights = {**weights, "news": min(weights.get("news", 0.15) + 0.05, 0.35)}
            continue  # re-run pipeline

        # ── Reroute not needed — finalize ─────────────────────────────────────
        break

    # ── Step 5: Generate Gemini explanation ──────────────────────────────────
    await _emit("status", {"step": "explanation", "message": "Generating AI route reasoning…"})
    explanation = await _gemini_explanation(best_route, scores, len(candidates))

    elapsed = round(time.time() - start, 2)
    await _emit("complete", {"step": "complete", "message": "Analysis complete ✓"})

    # ── Attach risk scores to best_route ─────────────────────────────────────
    best_route["risk_scores"] = {
        "weather_risk": best_score.get("weather_risk", 0),
        "traffic_risk": best_score.get("traffic_risk", 0),
        "news_risk":    best_score.get("news_risk", 0),
        "total_risk":   best_score.get("total_risk", 0),
    }

    result = {
        "status": "success",
        "processing_time_seconds": elapsed,
        "iterations": iteration,
        "monitor_reason": monitor_reason,
        "best_route": {
            "route_id": best_route.get("route_id"),
            "geometry": best_route.get("geometry"),
            "distance_km": best_route.get("distance_km"),
            "duration_hours": best_route.get("duration_hours"),
            "cost_estimate": best_route.get("cost_estimate"),
            "waypoints": best_route.get("waypoints"),
            "risk_scores": best_route["risk_scores"],
        },
        "explanation": explanation,
        "all_routes": [
            {
                "route_id": r["route_id"],
                "distance_km": r["distance_km"],
                "duration_hours": r["duration_hours"],
                "cost_estimate": r["cost_estimate"],
                "waypoints": r["waypoints"],
                "scores": next((s for s in scores if s["route_id"] == r["route_id"]), {}),
            }
            for r in candidates
        ],
    }

    # ── Persist to Supabase ──────────────────────────────────────────────────
    if supabase is not None:
        try:
            log_entry = {
                "route_id": best_route.get("route_id"),
                "risk_score": float(best_score.get("total_risk", 0)),
                "confidence": float(1 - best_score.get("total_risk", 0)),
                "recommendation": (
                    "reroute" if best_score.get("total_risk", 0) > 0.6
                    else "delay" if best_score.get("total_risk", 0) > 0.35
                    else "continue"
                ),
                "reasoning": explanation,
                "raw_data": {
                    "weather_risks": weather_risks,
                    "traffic_risks": traffic_risks,
                    "news_risks": news_risks,
                },
                "alternative_route": (
                    result["all_routes"][1] if len(result["all_routes"]) > 1 else None
                ),
            }
            supabase.table("prediction_logs").insert(log_entry).execute()
        except Exception as e:
            logger.warning(f"Failed to persist optimization to Supabase: {e}")

    return result


# ── Validation helper ─────────────────────────────────────────────────────────

def _validate(req: OptimizeRouteRequest):
    if not (-180 <= req.source[0] <= 180 and -90 <= req.source[1] <= 90):
        raise HTTPException(400, "Invalid source coordinates")
    if not (-180 <= req.destination[0] <= 180 and -90 <= req.destination[1] <= 90):
        raise HTTPException(400, "Invalid destination coordinates")


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/optimize-route")
async def optimize_route(req: OptimizeRouteRequest):
    """Non-streaming: returns full result when pipeline completes."""
    _validate(req)
    try:
        return await _run_pipeline(req.source, req.destination)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Optimization error: {e}", exc_info=True)
        raise HTTPException(500, f"Route optimization failed: {e}")


@router.post("/optimize-route/stream")
async def optimize_route_stream(req: OptimizeRouteRequest):
    """
    SSE streaming: emits progress events, then final 'result' event.
    Event types: status | routes_generated | scores | decision | result | error
    """
    _validate(req)

    queue: asyncio.Queue = asyncio.Queue()

    def _sse(event: str, data: dict) -> str:
        return f"event: {event}\ndata: {json.dumps(data)}\n\n"

    async def emit(event: str, data: dict):
        await queue.put(_sse(event, data))

    async def _run():
        try:
            result = await _run_pipeline(req.source, req.destination, emit=emit)
            await queue.put(_sse("result", result))
        except Exception as e:
            logger.error(f"[SSE] Pipeline failed: {e}", exc_info=True)
            await queue.put(_sse("error", {"message": str(e)}))
        finally:
            await queue.put(None)

    asyncio.create_task(_run())

    async def _generator():
        yield ": keep-alive\n\n"
        while True:
            chunk = await queue.get()
            if chunk is None:
                break
            yield chunk

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
