import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  ThreadPrimitive,
  useExternalStoreRuntime,
  type AppendMessage,
  type ThreadMessageLike,
} from '@assistant-ui/react'
import {
  AlertTriangle,
  BookOpen,
  Bot,
  CalendarCheck,
  Check,
  FileText,
  Loader2,
  MessageSquarePlus,
  SendHorizontal,
  Wrench,
  X,
} from 'lucide-react'

import { Link } from 'react-router'

import { useAuth } from '@/auth/AuthProvider'
import { roleHome } from '@/auth/roles'
import { FormError } from '@/components/AuthLayout'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { NetworkError, errorCode, errorMessage } from '@/lib/api'
import {
  answerCard,
  getConversation,
  listConversations,
  sendMessage,
  startConversation,
  type CardTime,
  type ChatEvent,
  type Citation,
  type ConfirmationCard as Card,
  type Conversation,
} from '@/lib/chat'
import { cn } from '@/lib/utils'
import { emptySoap, soapSections, type SoapForm } from '@/lib/visitNotes'

/** A Confirmation card on screen, with what the user did with it. */
type CardItem = Card & { answer?: 'answering' | 'confirmed' | 'cancelled' }

/** One message on screen. Assistant messages also carry what happened while answering. */
type ChatItem = {
  id: string
  role: 'user' | 'assistant'
  text: string
  agentLabel?: string
  citations: Citation[]
  cards: CardItem[]
  error?: { code: string; message: string }
}

type Update = (change: (item: ChatItem) => ChatItem) => void

/** What the assistant is doing right now, for the live indicator. */
type Activity = { agent: string; tool?: string }

const AGENT_LABELS: Record<string, string> = { coordinator: 'Coordinator' }

let nextId = 0
const newId = () => `local-${++nextId}`

function textOf(message: AppendMessage): string {
  return message.content
    .map((part) => (part.type === 'text' ? part.text : ''))
    .join('')
    .trim()
}

function toThreadMessage(item: ChatItem): ThreadMessageLike {
  return { id: item.id, role: item.role, content: [{ type: 'text', text: item.text }] }
}

/** Stories 33-36: saved Conversations, "New chat", streamed replies with a live
 * agent/tool indicator, and a friendly message when the assistant is busy. */
export function ChatPage() {
  const [conversations, setConversations] = useState<Conversation[] | null>(null)
  const [activeId, setActiveId] = useState<number | null>(null)
  const [items, setItems] = useState<ChatItem[]>([])
  const [running, setRunning] = useState(false)
  const [activity, setActivity] = useState<Activity | null>(null)
  const [error, setError] = useState<string | null>(null)
  const abort = useRef<AbortController | null>(null)

  const refreshList = useCallback(async () => {
    const list = await listConversations()
    setConversations(list)
    return list
  }, [])

  const open = useCallback(async (id: number) => {
    abort.current?.abort()
    setActiveId(id)
    setItems([])
    setError(null)
    try {
      const detail = await getConversation(id)
      const shown: ChatItem[] = detail.messages.map((m, index) => ({
        id: `${id}-${index}`,
        role: m.role,
        text: m.text,
        agentLabel: m.agent ? (AGENT_LABELS[m.agent] ?? m.agent) : undefined,
        citations: m.citations ?? [],
        cards: [],
      }))
      if (detail.pending.length > 0) {
        // A change still waiting for Confirm or Cancel from an earlier visit.
        shown.push({ id: `${id}-pending`, role: 'assistant', text: '', citations: [], cards: detail.pending })
      }
      setItems(shown)
    } catch {
      setError('Could not open this conversation. Refresh the page to try again.')
    }
  }, [])

  useEffect(() => {
    let current = true
    refreshList().then(
      (list) => current && list.length > 0 && void open(list[0].id),
      () => current && setError('Could not load your conversations. Refresh the page to try again.'),
    )
    return () => {
      current = false
      abort.current?.abort()
    }
  }, [refreshList, open])

  const newChat = () => {
    abort.current?.abort()
    setActiveId(null)
    setItems([])
    setError(null)
  }

  const onNew = async (message: AppendMessage) => {
    const text = textOf(message)
    if (!text) return
    setError(null)
    let conversationId = activeId
    if (conversationId === null) {
      try {
        conversationId = (await startConversation()).id
        setActiveId(conversationId)
      } catch {
        setError('Could not start a conversation. Try again in a moment.')
        return
      }
    }

    // The backend cancels a card that is still waiting when a new message arrives.
    setItems((list) => list.map((item) => ({ ...item, cards: item.cards.map(closeWaiting) })))
    await runTurn(text, (onEvent, signal) => sendMessage(conversationId, text, onEvent, signal))
  }

  /** Stream one turn into a new assistant reply (after the user's message, if any). */
  const runTurn = async (
    userText: string | null,
    start: (onEvent: (event: ChatEvent) => void, signal: AbortSignal) => Promise<void>,
  ): Promise<boolean> => {
    const replyId = newId()
    setItems((list) => [
      ...list,
      ...(userText === null ? [] : [{ id: newId(), role: 'user' as const, text: userText, citations: [], cards: [] }]),
      { id: replyId, role: 'assistant', text: '', citations: [], cards: [] },
    ])
    const update: Update = (change) =>
      setItems((list) => list.map((item) => (item.id === replyId ? change(item) : item)))

    const controller = new AbortController()
    abort.current = controller
    setRunning(true)
    setActivity({ agent: 'Assistant' })
    let ok = true
    try {
      await start((event) => handle(event, update), controller.signal)
    } catch (failure) {
      ok = false
      if (!controller.signal.aborted) {
        update((item) => ({
          ...item,
          error: {
            code: errorCode(failure) ?? (failure instanceof NetworkError ? 'network' : 'failed'),
            message: errorMessage(failure) ?? 'The message could not be sent. Try again.',
          },
        }))
      }
    } finally {
      if (abort.current === controller) {
        setRunning(false)
        setActivity(null)
      }
      void refreshList().catch(() => undefined) // the first message names the Conversation
    }
    return ok
  }

  /** Confirm or Cancel a card; the rest of the turn streams in as a new reply. */
  const onAnswer = async (card: CardItem, confirmed: boolean, soap?: SoapForm) => {
    if (activeId === null || running) return
    const conversationId = activeId
    const mark = (answer: CardItem['answer']) =>
      setItems((list) =>
        list.map((item) => ({
          ...item,
          cards: item.cards.map((c) => (c.interrupt_id === card.interrupt_id ? { ...c, answer } : c)),
        })),
      )
    mark('answering')
    const ok = await runTurn(null, (onEvent, signal) =>
      answerCard(conversationId, card.interrupt_id, confirmed, onEvent, signal, soap),
    )
    mark(ok ? (confirmed ? 'confirmed' : 'cancelled') : undefined)
  }

  const handle = (event: ChatEvent, update: Update) => {
    switch (event.event) {
      case 'agent_step':
        AGENT_LABELS[event.agent] = event.label
        setActivity({ agent: event.label })
        update((item) => ({ ...item, agentLabel: event.label, text: '' }))
        break
      case 'text_delta':
        update((item) => ({ ...item, text: item.text + event.text }))
        break
      case 'tool_call':
        setActivity((now) => ({ agent: now?.agent ?? 'Assistant', tool: event.tool }))
        break
      case 'tool_result':
        setActivity((now) => ({ agent: now?.agent ?? 'Assistant' }))
        break
      case 'citation': {
        const { event: _kind, ...citation } = event
        update((item) => ({ ...item, citations: [...item.citations, citation] }))
        break
      }
      case 'confirmation_card': {
        const { event: _kind, ...card } = event
        update((item) => ({ ...item, cards: [...item.cards, card] }))
        break
      }
      case 'final_text':
        update((item) => ({ ...item, text: event.text, citations: event.citations ?? item.citations }))
        break
      case 'error':
        update((item) => ({ ...item, error: { code: event.code, message: event.message } }))
        break
    }
  }

  const byId = useMemo(() => new Map(items.map((item) => [item.id, item])), [items])
  const runtime = useExternalStoreRuntime<ChatItem>({
    messages: items,
    isRunning: running,
    convertMessage: toThreadMessage,
    onNew,
  })

  return (
    <section className="flex h-[calc(100svh-8.5rem)] min-h-[28rem] gap-4">
      <aside className="hidden w-60 shrink-0 flex-col gap-3 md:flex">
        <Button onClick={newChat} variant="outline" className="justify-start">
          <MessageSquarePlus /> New chat
        </Button>
        <nav aria-label="Conversations" className="flex-1 space-y-1 overflow-y-auto">
          {conversations === null && !error && <p className="px-2 text-sm text-muted-foreground">Loading…</p>}
          {conversations?.length === 0 && <p className="px-2 text-sm text-muted-foreground">No conversations yet.</p>}
          {conversations?.map((c) => (
            <button
              key={c.id}
              type="button"
              onClick={() => void open(c.id)}
              aria-current={c.id === activeId ? 'page' : undefined}
              className={cn(
                'block w-full truncate rounded-md px-2 py-1.5 text-left text-sm hover:bg-accent',
                c.id === activeId ? 'bg-accent font-medium' : 'text-muted-foreground',
              )}
            >
              {c.title}
            </button>
          ))}
        </nav>
      </aside>

      <AssistantRuntimeProvider runtime={runtime}>
        <ThreadPrimitive.Root className="flex min-w-0 flex-1 flex-col rounded-lg border bg-card">
          <div className="flex items-center justify-between border-b px-4 py-2 md:hidden">
            <span className="text-sm font-medium">Assistant</span>
            <Button onClick={newChat} variant="ghost" size="sm">
              <MessageSquarePlus /> New chat
            </Button>
          </div>
          <ThreadPrimitive.Viewport className="flex-1 space-y-4 overflow-y-auto p-4">
            {items.length === 0 && (
              <div className="mx-auto mt-12 max-w-sm space-y-2 text-center text-muted-foreground">
                <Bot className="mx-auto size-8 text-primary" />
                <p className="font-medium text-foreground">How can I help?</p>
                <p className="text-sm">Ask in English or Roman Urdu. Your conversations are saved.</p>
              </div>
            )}
            <ThreadPrimitive.Messages>
              {({ message }) => {
                const item = byId.get(message.id)
                return item ? (
                  <Bubble
                    item={item}
                    running={running && item === items[items.length - 1]}
                    busy={running}
                    onAnswer={onAnswer}
                  />
                ) : null
              }}
            </ThreadPrimitive.Messages>
          </ThreadPrimitive.Viewport>

          <div className="space-y-2 border-t p-3">
            <FormError message={error} />
            {activity && <ActivityLine activity={activity} />}
            <ComposerPrimitive.Root className="flex items-end gap-2">
              <ComposerPrimitive.Input
                rows={1}
                autoFocus
                placeholder="Type a message…"
                aria-label="Message"
                maxLength={2000}
                className="max-h-40 min-h-9 flex-1 resize-none rounded-md border bg-background px-3 py-2 text-sm outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50"
              />
              <ComposerPrimitive.Send asChild>
                <Button size="icon" aria-label="Send">
                  <SendHorizontal />
                </Button>
              </ComposerPrimitive.Send>
            </ComposerPrimitive.Root>
          </div>
        </ThreadPrimitive.Root>
      </AssistantRuntimeProvider>
    </section>
  )
}

function ActivityLine({ activity }: { activity: Activity }) {
  return (
    <p role="status" className="flex items-center gap-2 text-xs text-muted-foreground">
      <Loader2 className="size-3.5 animate-spin" />
      <span>
        <span className="font-medium text-foreground">{activity.agent}</span>
        {activity.tool ? (
          <>
            {' '}
            is running <Wrench className="inline size-3" /> <code>{activity.tool}</code>
          </>
        ) : (
          ' is working…'
        )}
      </span>
    </p>
  )
}

function closeWaiting(card: CardItem): CardItem {
  return card.answer ? card : { ...card, answer: 'cancelled' }
}

function Bubble({
  item,
  running,
  busy,
  onAnswer,
}: {
  item: ChatItem
  running: boolean
  busy: boolean
  onAnswer: (card: CardItem, confirmed: boolean, soap?: SoapForm) => void
}) {
  if (item.role === 'user') {
    return (
      <div className="flex justify-end">
        <p className="max-w-[80%] whitespace-pre-wrap rounded-lg bg-primary px-3 py-2 text-sm text-primary-foreground">
          {item.text}
        </p>
      </div>
    )
  }
  return (
    <div className="max-w-[85%] space-y-2">
      {item.agentLabel && <p className="text-xs text-muted-foreground">{item.agentLabel}</p>}
      {(item.text || (running && !item.error)) && (
        <p className="whitespace-pre-wrap rounded-lg bg-muted px-3 py-2 text-sm">
          {item.text ? <ReplyText text={item.text} /> : <span className="text-muted-foreground">…</span>}
        </p>
      )}
      {item.citations.map((citation, index) => (
        <CitationCard key={index} citation={citation} />
      ))}
      {item.cards.map((card) =>
        card.action === 'visit_note' ? (
          <VisitNoteCard key={card.interrupt_id} card={card} busy={busy} onAnswer={onAnswer} />
        ) : (
          <ConfirmationCard key={card.interrupt_id} card={card} busy={busy} onAnswer={onAnswer} />
        ),
      )}
      {item.error && (
        <p
          role="alert"
          className="flex gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900"
        >
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          <span>
            {item.error.message}
            {item.error.code === 'assistant_busy' && <BusyLink />}
          </span>
        </p>
      )}
    </div>
  )
}

/** MA-25: when every model is busy, the way to the screens that do the same without chat. */
function BusyLink() {
  const { state } = useAuth()
  if (state.status !== 'signedIn') return null
  return (
    <>
      {' '}
      <Link to={roleHome[state.me.role]} className="font-medium underline underline-offset-2">
        Open your screens
      </Link>
    </>
  )
}

/** A Reference Document the answer is drawn from (MA-22), linking to its source. */
function CitationCard({ citation }: { citation: Citation }) {
  const title = citation.document || 'Reference Document'
  const url = citation.source_url && /^https?:\/\//.test(citation.source_url) ? citation.source_url : null
  return (
    <div className="rounded-lg border px-3 py-2 text-xs">
      <p className="flex items-center gap-1.5 font-medium">
        <BookOpen className="size-3.5 shrink-0" />
        <span>
          Source:{' '}
          {url ? (
            <a href={url} target="_blank" rel="noopener noreferrer" className="underline underline-offset-2">
              {title}
            </a>
          ) : (
            title
          )}
        </span>
      </p>
      {citation.passage && <p className="mt-1 text-muted-foreground">{citation.passage}</p>}
      {(url || citation.source_date) && (
        <p className="mt-1 truncate text-muted-foreground">
          {url && new URL(url).hostname}
          {url && citation.source_date && ' · '}
          {citation.source_date && `checked ${citation.source_date}`}
        </p>
      )}
    </div>
  )
}

const CARD_TITLES: Record<string, { english: string; roman_urdu: string }> = {
  book: { english: 'Book this appointment?', roman_urdu: 'Yeh appointment book karein?' },
  reschedule: { english: 'Move this appointment?', roman_urdu: 'Appointment ka waqt badlein?' },
  cancel: { english: 'Cancel this appointment?', roman_urdu: 'Yeh appointment cancel karein?' },
  no_show: { english: 'Mark this appointment as No-show?', roman_urdu: 'Isay No-show mark karein?' },
  register_walk_in: { english: 'Register this Walk-in Patient?', roman_urdu: 'Yeh Walk-in Patient register karein?' },
}
const OTHER_TITLE = { english: 'Make this change?', roman_urdu: 'Yeh change karein?' }

function formatWhen(when: Partial<CardTime>): string {
  if (!when.date) return ''
  const [year, month, day] = when.date.split('-').map(Number)
  const date = new Date(year, month - 1, day).toLocaleDateString('en-GB', {
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric',
  })
  return when.time ? `${date}, ${when.time}` : date
}

/** MA-20: a change waiting for the user. Nothing changes until Confirm; Cancel leaves
 * everything as it was. */
function ConfirmationCard({
  card,
  busy,
  onAnswer,
}: {
  card: CardItem
  busy: boolean
  onAnswer: (card: CardItem, confirmed: boolean, soap?: SoapForm) => void
}) {
  const language = card.language === 'roman_urdu' ? 'roman_urdu' : 'english'
  const title = (CARD_TITLES[card.action] ?? OTHER_TITLE)[language]
  const rows: [string, string][] = []
  if (card.doctor) rows.push(['Doctor', card.specialty ? `${card.doctor} (${card.specialty})` : card.doctor])
  if (card.patient) rows.push(['Patient', card.patient])
  if (card.from) rows.push(['From', formatWhen(card.from)])
  if (card.date) rows.push([card.from ? 'To' : 'When', formatWhen(card)])
  for (const [key, value] of Object.entries(card.details ?? {})) rows.push([key.replace(/_/g, ' '), String(value)])
  const waiting = card.answer === undefined

  return (
    <section
      aria-label="Confirmation"
      className={cn('space-y-3 rounded-lg border px-3 py-3 text-sm', waiting && 'border-primary/60 bg-primary/5')}
    >
      <p className="flex items-center gap-1.5 font-medium">
        <CalendarCheck className="size-4 text-primary" /> {title}
      </p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        {rows.map(([label, value]) => (
          <div key={label} className="contents">
            <dt className="capitalize text-muted-foreground">{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {waiting || card.answer === 'answering' ? (
        <div className="flex gap-2">
          <Button size="sm" disabled={busy} onClick={() => onAnswer(card, true)}>
            {card.answer === 'answering' ? <Loader2 className="animate-spin" /> : <Check />} Confirm
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => onAnswer(card, false)}>
            <X /> Cancel
          </Button>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          {card.answer === 'confirmed' ? 'Confirmed.' : 'Cancelled: nothing was changed.'}
        </p>
      )}
    </section>
  )
}

/** MA-23: the SOAP Draft for the Doctor to edit. Only the text in the fields when the
 * Doctor clicks "Approve and save" is saved as the Visit Note; Cancel saves nothing. */
function VisitNoteCard({
  card,
  busy,
  onAnswer,
}: {
  card: CardItem
  busy: boolean
  onAnswer: (card: CardItem, confirmed: boolean, soap?: SoapForm) => void
}) {
  const [form, setForm] = useState<SoapForm>({ ...emptySoap, ...card.draft })
  const waiting = card.answer === undefined
  const editable = waiting && !busy
  const id = (key: string) => `card-${card.interrupt_id}-${key}`

  return (
    <section
      aria-label="Visit Note approval"
      className={cn('space-y-3 rounded-lg border px-3 py-3 text-sm', waiting && 'border-primary/60 bg-primary/5')}
    >
      <p className="flex items-center gap-1.5 font-medium">
        <FileText className="size-4 text-primary" /> Approve this Visit Note?
      </p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
        {card.patient && (
          <div className="contents">
            <dt className="text-muted-foreground">Patient</dt>
            <dd>{card.patient}</dd>
          </div>
        )}
        {card.date && (
          <div className="contents">
            <dt className="text-muted-foreground">When</dt>
            <dd>{formatWhen(card)}</dd>
          </div>
        )}
      </dl>
      <p className="text-xs text-muted-foreground">AI draft: check and edit every section. Only what you approve is saved.</p>
      {soapSections.map(({ key, label }) => (
        <div key={key} className="space-y-1">
          <Label htmlFor={id(key)}>{label}</Label>
          <Textarea
            id={id(key)}
            rows={key === 'plan' ? 3 : 2}
            maxLength={5000}
            value={form[key]}
            readOnly={!editable}
            onChange={(e) => setForm({ ...form, [key]: e.target.value })}
          />
        </div>
      ))}
      {waiting || card.answer === 'answering' ? (
        <div className="space-y-2">
          {!form.plan.trim() && <p className="text-xs text-destructive">Write the Plan: it is what the Patient sees.</p>}
          <div className="flex gap-2">
            <Button size="sm" disabled={busy || !form.plan.trim()} onClick={() => onAnswer(card, true, form)}>
              {card.answer === 'answering' ? <Loader2 className="animate-spin" /> : <Check />} Approve and save
            </Button>
            <Button size="sm" variant="outline" disabled={busy} onClick={() => onAnswer(card, false)}>
              <X /> Cancel
            </Button>
          </div>
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          {card.answer === 'confirmed' ? 'Approved.' : 'Cancelled: nothing was saved.'}
        </p>
      )}
    </section>
  )
}

/** A reply as plain text with its line breaks; **bold** is drawn bold and its asterisks hidden. */
function ReplyText({ text }: { text: string }) {
  return (
    <>
      {text.split(/(\*\*[^*\n]+\*\*)/g).map((piece, index) =>
        /^\*\*[^*\n]+\*\*$/.test(piece) ? <strong key={index}>{piece.slice(2, -2)}</strong> : piece,
      )}
    </>
  )
}
