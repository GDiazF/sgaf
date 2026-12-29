import { useEffect, useRef } from 'react'

/**
 * Polling resiliente:
 * - Pausa automáticamente cuando la pestaña está oculta (document.hidden).
 * - Evita solapamiento de solicitudes (in-flight guard + setTimeout tras completar).
 * - Cancela solicitudes en vuelo al desmontar o cambiar dependencias (AbortController).
 * - Reanuda inmediatamente al volver a la pestaña visible.
 */
export function useSafePolling(
  callback,
  intervalMs,
  { enabled = true, immediate = true, runOnVisible = true, deps = [] } = {},
) {
  const callbackRef = useRef(callback)
  callbackRef.current = callback

  useEffect(() => {
    if (!enabled) return undefined

    let disposed = false
    let timerId = null
    let inFlight = false
    let controller = null

    const clearTimer = () => {
      if (timerId !== null) {
        clearTimeout(timerId)
        timerId = null
      }
    }

    const scheduleNext = () => {
      clearTimer()
      if (disposed || (typeof document !== 'undefined' && document.hidden)) return
      timerId = setTimeout(() => {
        run(true)
      }, intervalMs)
    }

    const run = async (isPollTick = false) => {
      if (disposed || inFlight) return
      if (typeof document !== 'undefined' && document.hidden) return

      inFlight = true
      controller = new AbortController()
      try {
        await callbackRef.current({ signal: controller.signal, isPollTick })
      } catch {
        // Los errores individuales se manejan dentro del callback
      } finally {
        inFlight = false
        controller = null
        scheduleNext()
      }
    }

    const handleVisibilityChange = () => {
      if (disposed) return
      if (document.hidden) {
        clearTimer()
      } else if (runOnVisible) {
        run(true)
      } else {
        scheduleNext()
      }
    }

    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange)
    }

    if (immediate) {
      run(false)
    } else {
      scheduleNext()
    }

    return () => {
      disposed = true
      clearTimer()
      if (controller) controller.abort()
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleVisibilityChange)
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [enabled, intervalMs, immediate, runOnVisible, ...deps])
}
