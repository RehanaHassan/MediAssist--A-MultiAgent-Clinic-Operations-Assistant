import { useEffect, useState, type ComponentProps, type FormEvent } from 'react'
import { ChevronLeft, ChevronRight, Loader2 } from 'lucide-react'

import type { Role } from '@/auth/roles'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { api, ApiError } from '@/lib/api'
import { cn } from '@/lib/utils'

/** GET /activity-log entry. */
type Entry = {
  id: number
  timestamp: string
  user_id: number | null
  user_name: string | null
  role: Role | null
  action: string
  args_summary: string
  result: string
}

type Page = { items: Entry[]; total: number; page: number; page_size: number; timezone: string }

type Filters = { user_id: string; role: string; action: string; result: string; date_from: string; date_to: string }

const emptyFilters: Filters = { user_id: '', role: '', action: '', result: '', date_from: '', date_to: '' }
const PAGE_SIZE = 25
const roles: Role[] = ['Patient', 'Receptionist', 'Doctor', 'Admin']

function Select({ className, ...props }: ComponentProps<'select'>) {
  return (
    <select
      className={cn(
        'flex h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none',
        'focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50',
        className,
      )}
      {...props}
    />
  )
}

function query(filters: Filters, page: number): string {
  const params = new URLSearchParams({ page: String(page), page_size: String(PAGE_SIZE) })
  for (const [key, value] of Object.entries(filters)) if (value) params.set(key, value)
  return params.toString()
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 422) return 'Check the filters: the start date must not be after the end date.'
  return 'Could not load the Activity Log. Try again.'
}

/** Admin: who did what, and when (story 60). Read only. */
export function ActivityLogPage() {
  const [draft, setDraft] = useState<Filters>(emptyFilters)
  const [filters, setFilters] = useState<Filters>(emptyFilters)
  const [page, setPage] = useState(1)
  const [loaded, setLoaded] = useState<{ key: string; data: Page | null; error: string | null } | null>(null)
  const [actions, setActions] = useState<string[]>([])

  useEffect(() => {
    api.get<string[]>('/activity-log/actions').then(setActions, () => setActions([]))
  }, [])

  // The page shown is the last one loaded; it is "loading" until the current query's answer arrives.
  const key = query(filters, page)
  useEffect(() => {
    let current = true
    api.get<Page>(`/activity-log?${key}`).then(
      (data) => current && setLoaded({ key, data, error: null }),
      (err) => current && setLoaded((prev) => ({ key, data: prev?.data ?? null, error: errorMessage(err) })),
    )
    return () => {
      current = false
    }
  }, [key])

  const loading = loaded?.key !== key
  const data = loaded?.data ?? null
  const error = loading ? null : (loaded?.error ?? null)

  const set = (key: keyof Filters) => (event: { target: { value: string } }) =>
    setDraft((d) => ({ ...d, [key]: event.target.value }))

  const apply = (event: FormEvent) => {
    event.preventDefault()
    setPage(1)
    setFilters(draft)
  }

  const clear = () => {
    setDraft(emptyFilters)
    setFilters(emptyFilters)
    setPage(1)
  }

  const formatTime = (iso: string) =>
    new Intl.DateTimeFormat('en-GB', {
      dateStyle: 'medium',
      timeStyle: 'short',
      timeZone: data?.timezone,
    }).format(new Date(iso))

  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1
  const first = data && data.total > 0 ? (page - 1) * PAGE_SIZE + 1 : 0
  const last = data ? Math.min(page * PAGE_SIZE, data.total) : 0

  return (
    <section className="space-y-6">
      <div className="space-y-1">
        <h1 className="text-2xl font-semibold tracking-tight">Activity log</h1>
        <p className="text-muted-foreground">
          Who did what, and when. Entries are permanent and cannot be edited.
        </p>
      </div>

      <form onSubmit={apply} className="grid gap-4 rounded-lg border bg-card p-4 sm:grid-cols-3 lg:grid-cols-6">
        <div className="space-y-1.5">
          <Label htmlFor="f-user">User ID</Label>
          <Input id="f-user" inputMode="numeric" value={draft.user_id} onChange={set('user_id')} placeholder="Any" />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="f-role">Role</Label>
          <Select id="f-role" value={draft.role} onChange={set('role')}>
            <option value="">Any</option>
            {roles.map((role) => (
              <option key={role}>{role}</option>
            ))}
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="f-action">Action</Label>
          <Select id="f-action" value={draft.action} onChange={set('action')}>
            <option value="">Any</option>
            {actions.map((action) => (
              <option key={action}>{action}</option>
            ))}
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="f-result">Result</Label>
          <Select id="f-result" value={draft.result} onChange={set('result')}>
            <option value="">Any</option>
            <option value="success">Success</option>
            <option value="refused">Refused</option>
          </Select>
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="f-from">From</Label>
          <Input id="f-from" type="date" value={draft.date_from} onChange={set('date_from')} />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="f-to">To</Label>
          <Input id="f-to" type="date" value={draft.date_to} onChange={set('date_to')} />
        </div>
        <div className="flex gap-2 sm:col-span-3 lg:col-span-6">
          <Button type="submit">Apply filters</Button>
          <Button type="button" variant="outline" onClick={clear}>
            Clear
          </Button>
        </div>
      </form>

      {error && <div className="rounded-lg border border-destructive/30 bg-destructive/5 p-4 text-sm">{error}</div>}

      <div className="overflow-x-auto rounded-lg border">
        <table className="w-full text-sm">
          <thead className="bg-muted/50 text-left text-muted-foreground">
            <tr>
              <th className="px-3 py-2 font-medium">Time</th>
              <th className="px-3 py-2 font-medium">Who</th>
              <th className="px-3 py-2 font-medium">Role</th>
              <th className="px-3 py-2 font-medium">Action</th>
              <th className="px-3 py-2 font-medium">Details</th>
              <th className="px-3 py-2 font-medium">Result</th>
            </tr>
          </thead>
          <tbody>
            {loading && !data && (
              <tr>
                <td colSpan={6} className="px-3 py-8 text-center text-muted-foreground">
                  <Loader2 className="mr-2 inline size-4 animate-spin" /> Loading…
                </td>
              </tr>
            )}
            {data?.items.length === 0 && (
              <tr>
                <td colSpan={6} className="px-3 py-8 text-center text-muted-foreground">
                  No entries match these filters.
                </td>
              </tr>
            )}
            {data?.items.map((entry) => {
              const refused = entry.result.startsWith('refused')
              return (
                <tr key={entry.id} className={cn('border-t align-top', loading && 'opacity-60')}>
                  <td className="whitespace-nowrap px-3 py-2">{formatTime(entry.timestamp)}</td>
                  <td className="px-3 py-2">
                    {entry.user_id === null ? (
                      <span className="text-muted-foreground">System</span>
                    ) : (
                      <>
                        {entry.user_name ?? 'User'}{' '}
                        <span className="text-muted-foreground">#{entry.user_id}</span>
                      </>
                    )}
                  </td>
                  <td className="px-3 py-2">{entry.role ?? '—'}</td>
                  <td className="px-3 py-2 font-mono text-xs">{entry.action}</td>
                  <td className="max-w-sm break-words px-3 py-2 font-mono text-xs text-muted-foreground">
                    {entry.args_summary || '—'}
                  </td>
                  <td className="px-3 py-2">
                    <span
                      className={cn(
                        'inline-block rounded px-1.5 py-0.5 text-xs',
                        refused ? 'bg-destructive/10 text-destructive' : 'bg-primary/10 text-primary',
                      )}
                    >
                      {entry.result}
                    </span>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      <div className="flex items-center justify-between text-sm text-muted-foreground">
        <span>{data ? `${first}–${last} of ${data.total}` : ''}</span>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" disabled={page <= 1 || loading} onClick={() => setPage((p) => p - 1)}>
            <ChevronLeft /> Newer
          </Button>
          <span>
            Page {page} of {pages}
          </span>
          <Button variant="outline" size="sm" disabled={page >= pages || loading} onClick={() => setPage((p) => p + 1)}>
            Older <ChevronRight />
          </Button>
        </div>
      </div>
    </section>
  )
}
