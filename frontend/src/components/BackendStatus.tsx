import { useEffect, useState } from 'react'
import { RefreshCw } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { api, type Health } from '@/lib/api'

type State = { kind: 'loading' } | { kind: 'ok'; health: Health } | { kind: 'error'; message: string }

async function fetchHealth(): Promise<State> {
  try {
    return { kind: 'ok', health: await api.get<Health>('/health') }
  } catch (error) {
    return { kind: 'error', message: error instanceof Error ? error.message : String(error) }
  }
}

/** Whether the frontend can reach the backend's /health endpoint. */
export function BackendStatus() {
  const [state, setState] = useState<State>({ kind: 'loading' })

  useEffect(() => {
    let active = true
    void fetchHealth().then((next) => active && setState(next))
    return () => {
      active = false
    }
  }, [])

  const recheck = () => {
    setState({ kind: 'loading' })
    void fetchHealth().then(setState)
  }

  return (
    <div className="flex items-center gap-4 rounded-lg border bg-card p-4">
      <div className="flex-1">
        <p className="text-sm font-medium">Backend status</p>
        {state.kind === 'loading' && <p className="text-sm text-muted-foreground">Checking…</p>}
        {state.kind === 'ok' && (
          <p className="text-sm text-primary">
            {state.health.status} · v{state.health.version} · database {state.health.database}
          </p>
        )}
        {state.kind === 'error' && <p className="text-sm text-destructive">Can't reach the backend: {state.message}</p>}
      </div>
      <Button variant="outline" size="sm" onClick={recheck}>
        <RefreshCw /> Check again
      </Button>
    </div>
  )
}
