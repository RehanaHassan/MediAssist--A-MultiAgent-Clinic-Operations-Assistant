import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  AssistantRuntimeProvider,
  ComposerPrimitive,
  ThreadPrimitive,
  useExternalStoreRuntime,
  type AppendMessage,
  type ThreadMessageLike,
} from '@assistant-ui/react'
import { AlertTriangle, BookOpen, Bot, CheckCircle2, Loader2, MessageSquarePlus, SendHorizontal, Wrench } from 'lucide-react'

import { FormError } from '@/components/AuthLayout'
import { Button } from '@/components/ui/button'
import { errorMessage } from '@/lib/api'
import {
  getConversation,
  listConversations,
  sendMessage,
  startConversation,
  type ChatEvent,
  type Conversation,
} from '@/lib/chat'
import { cn } from '@/lib/utils'

/** One message on screen. Assistant messages also carry what happened while answering. */
type ChatItem = {
  id: string
  role: 'user' | 'assistant'
  text: string
  agentLabel?: string
  citations: Record<string, unknown>[]
  cards: Record<string, unknown>[]
  error?: { code: string; message: string }
}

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
      setItems(
        detail.messages.map((m, index) => ({
          id: `${id}-${index}`,
          role: m.role,
          text: m.text,
          agentLabel: m.agent ? (AGENT_LABELS[m.agent] ?? m.agent) : undefined,
          citations: [],
          cards: [],
        })),
      )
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

    const replyId = newId()
    setItems((list) => [
      ...list,
      { id: newId(), role: 'user', text, citations: [], cards: [] },
      { id: replyId, role: 'assistant', text: '', citations: [], cards: [] },
    ])
    const update = (change: (item: ChatItem) => ChatItem) =>
      setItems((list) => list.map((item) => (item.id === replyId ? change(item) : item)))

    const controller = new AbortController()
    abort.current = controller
    setRunning(true)
    setActivity({ agent: 'Assistant' })
    try {
      await sendMessage(conversationId, text, (event) => handle(event, update), controller.signal)
    } catch (failure) {
      if (!controller.signal.aborted) {
        update((item) => ({
          ...item,
          error: { code: 'failed', message: errorMessage(failure) ?? 'The message could not be sent. Try again.' },
        }))
      }
    } finally {
      if (abort.current === controller) {
        setRunning(false)
        setActivity(null)
      }
      void refreshList().catch(() => undefined) // the first message names the Conversation
    }
  }

  const handle = (event: ChatEvent, update: (change: (item: ChatItem) => ChatItem) => void) => {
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
        update((item) => ({ ...item, text: event.text }))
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
                return item ? <Bubble item={item} running={running && item === items[items.length - 1]} /> : null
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
                className="max-h-40 min-h-9 flex-1 resize-none rounded-md border bg-background px-3 py-2 text-sm outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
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

function Bubble({ item, running }: { item: ChatItem; running: boolean }) {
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
          {item.text || <span className="text-muted-foreground">…</span>}
        </p>
      )}
      {item.citations.map((citation, index) => (
        <CitationCard key={index} citation={citation} />
      ))}
      {item.cards.map((card, index) => (
        <ConfirmationCard key={index} card={card} />
      ))}
      {item.error && (
        <p
          role="alert"
          className="flex gap-2 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-900"
        >
          <AlertTriangle className="mt-0.5 size-4 shrink-0" />
          {item.error.message}
        </p>
      )}
    </div>
  )
}

/** Placeholder: the Clinical Information agent (MA-22) fills these in. */
function CitationCard({ citation }: { citation: Record<string, unknown> }) {
  const title = typeof citation.document === 'string' ? citation.document : 'Reference Document'
  const passage = typeof citation.passage === 'string' ? citation.passage : null
  return (
    <div className="rounded-lg border px-3 py-2 text-xs">
      <p className="flex items-center gap-1.5 font-medium">
        <BookOpen className="size-3.5" /> Source: {title}
      </p>
      {passage && <p className="mt-1 text-muted-foreground">{passage}</p>}
    </div>
  )
}

/** Placeholder: Confirm and Cancel start working with the Appointments agent (MA-20). */
function ConfirmationCard({ card }: { card: Record<string, unknown> }) {
  const rows = Object.entries(card).filter(([key, value]) => key !== 'interrupt_id' && typeof value !== 'object')
  return (
    <div className="space-y-2 rounded-lg border px-3 py-2 text-sm">
      <p className="flex items-center gap-1.5 font-medium">
        <CheckCircle2 className="size-4" /> Please confirm
      </p>
      <dl className="grid grid-cols-[auto_1fr] gap-x-3 text-xs">
        {rows.map(([key, value]) => (
          <div key={key} className="contents">
            <dt className="capitalize text-muted-foreground">{key.replace(/_/g, ' ')}</dt>
            <dd>{String(value)}</dd>
          </div>
        ))}
      </dl>
      <div className="flex gap-2">
        <Button size="sm" disabled>
          Confirm
        </Button>
        <Button size="sm" variant="outline" disabled>
          Cancel
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">Confirming from the chat is coming soon; please use the screens.</p>
    </div>
  )
}
