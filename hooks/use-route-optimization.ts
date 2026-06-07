'use client'

import { useState, useCallback, useRef } from 'react'

const BACKEND = ''  // Use relative URLs — proxied via next.config.mjs rewrites to http://localhost:8000

// ── Shared types ───────────────────────────────────────────────────────────

export interface OptimizedRoute {
  route_id: string
  geometry: any
  distance_km: number
  duration_hours: number
  cost_estimate: number
  waypoints: { lon: number; lat: number }[]
  risk_scores: {
    weather_risk: number
    traffic_risk: number
    news_risk: number
    total_risk: number
  }
}

export interface OptimizationResult {
  status: string
  processing_time_seconds: number
  best_route: OptimizedRoute
  explanation: string
  original_route: any
  all_routes: {
    route_id: string
    distance_km: number
    duration_hours: number
    cost_estimate: number
    waypoints: { lon: number; lat: number }[]
    scores: {
      distance_score: number
      duration_score: number
      weather_risk: number
      traffic_risk: number
      news_risk: number
      cost_score: number
      total_risk: number
    }
  }[]
  risk_details: {
    weather_assessments: any[]
    news_assessments: any[]
    traffic_assessments: any[]
  }
  iterations: number
  monitor_reason: string
}

/** A single SSE progress log entry shown in the map nav panel */
export interface ProgressLog {
  id: number
  step: string
  message: string
  ts: number
}

/** Candidate route geometry received while streaming */
export interface CandidateRoute {
  route_id: string
  distance_km: number
  duration_hours: number
  geometry: GeoJSON.LineString | null
  waypoints: { lon: number; lat: number }[]
  is_best: boolean
}

// ── Streaming callbacks ────────────────────────────────────────────────────

export interface StreamCallbacks {
  onLog?: (log: ProgressLog) => void
  onCandidatesReady?: (routes: CandidateRoute[]) => void
  onDecision?: (bestRouteId: string) => void
  onComplete?: (result: OptimizationResult) => void
  onError?: (msg: string) => void
}

// ── Hook ──────────────────────────────────────────────────────────────────

export function useRouteOptimization() {
  const [result, setResult] = useState<OptimizationResult | null>(null)
  const [isOptimizing, setIsOptimizing] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // For progress display
  const [logs, setLogs] = useState<ProgressLog[]>([])
  const [candidateRoutes, setCandidateRoutes] = useState<CandidateRoute[]>([])
  const [bestRouteId, setBestRouteId] = useState<string | null>(null)

  const abortRef = useRef<AbortController | null>(null)
  const logIdRef = useRef(0)

  const _addLog = useCallback((step: string, message: string) => {
    const entry: ProgressLog = { id: ++logIdRef.current, step, message, ts: Date.now() }
    setLogs(prev => [...prev.slice(-19), entry])  // keep last 20
  }, [])

  // ── Streaming optimize ─────────────────────────────────────────────────

  const optimizeWithStream = useCallback(async (
    source: [number, number],       // [lon, lat]
    destination: [number, number],  // [lon, lat]
    callbacks: StreamCallbacks = {},
  ): Promise<OptimizationResult | null> => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    setIsOptimizing(true)
    setError(null)
    setLogs([])
    setCandidateRoutes([])
    setBestRouteId(null)
    setResult(null)

    try {
      const res = await fetch(`${BACKEND}/optimize-route/stream`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source, destination }),
        signal: controller.signal,
      })

      if (!res.ok || !res.body) {
        const errData = await res.json().catch(() => ({}))
        throw new Error(errData.detail || `HTTP ${res.status}`)
      }

      const reader = res.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      let finalResult: OptimizationResult | null = null

      while (true) {
        const { done, value } = await reader.read()
        if (done) break

        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop() ?? ''  // keep partial line

        let currentEvent = ''
        let currentData = ''

        for (const line of lines) {
          if (line.startsWith('event:')) {
            currentEvent = line.slice(6).trim()
          } else if (line.startsWith('data:')) {
            currentData = line.slice(5).trim()
          } else if (line === '') {
            // Dispatch the event
            if (currentEvent && currentData) {
              try {
                const payload = JSON.parse(currentData)

                if (currentEvent === 'status') {
                  _addLog(payload.step, payload.message)
                  callbacks.onLog?.({ id: logIdRef.current, step: payload.step, message: payload.message, ts: Date.now() })
                }

                else if (currentEvent === 'routes_generated') {
                  _addLog('routes_generated', payload.message)
                  const routes: CandidateRoute[] = (payload.routes || []).map((r: any) => ({
                    route_id: r.route_id,
                    distance_km: r.distance_km,
                    duration_hours: r.duration_hours,
                    geometry: r.geometry ?? null,
                    waypoints: r.waypoints ?? [],
                    is_best: false,
                  }))
                  setCandidateRoutes(routes)
                  callbacks.onCandidatesReady?.(routes)
                }

                else if (currentEvent === 'scores') {
                  _addLog('scores', payload.message)
                }

                else if (currentEvent === 'decision') {
                  _addLog('decision', payload.message)
                  const bestId = payload.best_route_id
                  setBestRouteId(bestId)
                  setCandidateRoutes(prev =>
                    prev.map(r => ({ ...r, is_best: r.route_id === bestId }))
                  )
                  callbacks.onDecision?.(bestId)
                }

                else if (currentEvent === 'result') {
                  finalResult = payload as OptimizationResult
                  setResult(finalResult)
                  callbacks.onComplete?.(finalResult)
                }

                else if (currentEvent === 'error') {
                  throw new Error(payload.message || 'Unknown error from SSE stream')
                }

              } catch (parseErr: any) {
                // JSON parse error on a single event — skip
                console.warn('[SSE] parse error:', parseErr.message)
              }
            }
            currentEvent = ''
            currentData = ''
          }
        }
      }

      setIsOptimizing(false)
      return finalResult

    } catch (err: any) {
      if (err.name === 'AbortError') {
        setIsOptimizing(false)
        return null
      }
      const msg = err.message || 'Route optimization failed'
      setError(msg)
      setIsOptimizing(false)
      callbacks.onError?.(msg)
      return null
    }
  }, [_addLog])

  // ── Non-streaming optimize (used by auto-optimize on page load) ────────

  const optimize = useCallback(async (
    source: [number, number],
    destination: [number, number],
  ): Promise<OptimizationResult | null> => {
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    setIsOptimizing(true)
    setError(null)

    try {
      const res = await fetch(`${BACKEND}/optimize-route`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ source, destination }),
        signal: controller.signal,
      })

      if (!res.ok) {
        const errData = await res.json().catch(() => ({}))
        throw new Error(errData.detail || `HTTP ${res.status}`)
      }

      const data: OptimizationResult = await res.json()
      setResult(data)
      setIsOptimizing(false)
      return data
    } catch (err: any) {
      if (err.name === 'AbortError') { setIsOptimizing(false); return null }
      const msg = err.message || 'Route optimization failed'
      setError(msg)
      setIsOptimizing(false)
      return null
    }
  }, [])

  const reset = useCallback(() => {
    abortRef.current?.abort()
    setResult(null)
    setError(null)
    setIsOptimizing(false)
    setLogs([])
    setCandidateRoutes([])
    setBestRouteId(null)
  }, [])

  return {
    result, isOptimizing, error,
    logs, candidateRoutes, bestRouteId,
    optimize,
    optimizeWithStream,
    reset,
  }
}
