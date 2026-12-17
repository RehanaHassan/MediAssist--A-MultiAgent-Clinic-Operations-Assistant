import { Plus, X } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { newBlockKey, WEEKDAYS, type DraftBlock } from '@/lib/staff'

/**
 * Story 54: the Weekly Schedule, one row per weekday with its blocks of hours.
 * A day with no blocks is a day off. Slots are 15 minutes, so times sit on the quarter hour.
 */
export function ScheduleEditor({
  blocks,
  onChange,
  disabled,
}: {
  blocks: DraftBlock[]
  onChange: (blocks: DraftBlock[]) => void
  disabled?: boolean
}) {
  const update = (key: number, change: Partial<DraftBlock>) =>
    onChange(blocks.map((b) => (b.key === key ? { ...b, ...change } : b)))
  const add = (weekday: number) => {
    const last = blocks.filter((b) => b.weekday === weekday).at(-1)
    const start = last ? last.end : '09:00'
    const end = last ? (Number(start.slice(0, 2)) < 22 ? `${String(Number(start.slice(0, 2)) + 1).padStart(2, '0')}${start.slice(2)}` : '23:45') : '13:00'
    onChange([...blocks, { key: newBlockKey(), weekday, start, end }])
  }

  return (
    <div className="divide-y rounded-lg border">
      {WEEKDAYS.map((day, weekday) => {
        const dayBlocks = blocks.filter((b) => b.weekday === weekday)
        return (
          <div key={day} className="flex flex-col gap-2 p-3 sm:flex-row sm:items-start">
            <p className="w-28 shrink-0 pt-1.5 text-sm font-medium">{day}</p>
            <div className="flex flex-1 flex-col gap-2">
              {dayBlocks.length === 0 && <p className="pt-1.5 text-sm text-muted-foreground">Day off</p>}
              {dayBlocks.map((b) => (
                <div key={b.key} className="flex items-center gap-2">
                  <Input
                    type="time"
                    step={900}
                    aria-label={`${day} start`}
                    className="w-32"
                    value={b.start}
                    disabled={disabled}
                    onChange={(e) => update(b.key, { start: e.target.value })}
                  />
                  <span className="text-sm text-muted-foreground">to</span>
                  <Input
                    type="time"
                    step={900}
                    aria-label={`${day} end`}
                    className="w-32"
                    value={b.end}
                    disabled={disabled}
                    onChange={(e) => update(b.key, { end: e.target.value })}
                  />
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove ${day} ${b.start}–${b.end}`}
                    disabled={disabled}
                    onClick={() => onChange(blocks.filter((x) => x.key !== b.key))}
                  >
                    <X />
                  </Button>
                </div>
              ))}
            </div>
            <Button type="button" variant="outline" size="sm" aria-label={`Add ${day} hours`} disabled={disabled} onClick={() => add(weekday)}>
              <Plus /> Hours
            </Button>
          </div>
        )
      })}
    </div>
  )
}
