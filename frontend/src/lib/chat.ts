/**
 * The chat API (MA-18): saved Conversations and one streamed turn per message.
 *
 * POST /chat/{id} answers with Server-Sent Events. EventSource can't send a body or the
 * Authorization header, so the stream is read from fetch.
 *
 * A write (book, reschedule, cancel, No-show) stops the turn with a `confirmation_card`
 * (MA-20); POST /chat/{id}/confirm answers it, and the rest of the turn streams back.
 * A Visit Note approval card (MA-23) holds an editable SOAP Draft, and Confirm sends the
 * Doctor's edited text back with it.
 */
import { ApiError, NetworkError, api, apiRequest, readBody } from '@/lib/api'
import type { SoapForm } from '@/lib/visitNotes'

export type Conversation = { id: number; title: string; created_at: string }

/** A Reference Document an answer is drawn from (MA-22). */
export type Citation = {
  agent?: string
  document_id?: number
  document: string // the document's title
  source_url?: string
  source_date?: string | null
  passage?: string // a short excerpt of the passage used
}

export type StoredMessage = {
  role: 'user' | 'assistant'
  text: string
  agent: string | null
  citations?: Citation[]
}

/** When an Appointment is (or was), as the backend sends it. */
export type CardTime = { date: string; weekday: string; time: string }

/** A change waiting for Confirm or Cancel. Nothing changes until Confirm. */
export type ConfirmationCard = Partial<CardTime> & {
  interrupt_id: string
  action: string // book, reschedule, cancel, no_show, register_walk_in, visit_note, or another tool's name
  tool?: string
  language?: 'english' | 'roman_urdu'
  doctor?: string
  specialty?: string
  patient?: string
  appointment_id?: number
  from?: CardTime // a reschedule's current time
  details?: Record<string, string> // a write without its own card layout
  draft?: SoapForm // visit_note: the SOAP Draft for the Doctor to edit and approve
}

export type ConversationDetail = Conversation & { messages: StoredMessage[]; pending: ConfirmationCard[] }

/** Every event the backend streams; `text_delta` pieces are replaced by `final_text`. */
export type ChatEvent =
  | { event: 'agent_step'; agent: string; label: string }
  | { event: 'text_delta'; agent: string; text: string }
  | { event: 'tool_call'; agent: string; tool: string; call_id: string }
  | { event: 'tool_result'; agent: string; tool: string; call_id: string; ok: boolean }
  | ({ event: 'citation' } & Citation)
  | ({ event: 'confirmation_card' } & ConfirmationCard)
  | { event: 'final_text'; agent: string | null; text: string; citations?: Citation[] }
  | { event: 'error'; code: string; message: string }

export const listConversations = () => api.get<Conversation[]>('/conversations')
export const startConversation = () => api.post<Conversation>('/conversations')
export const getConversation = (id: number) => api.get<ConversationDetail>(`/conversations/${id}`)

/** Send one message and call `onEvent` for each event as it arrives. */
export function sendMessage(
  conversationId: number,
  message: string,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  return streamEvents(`/chat/${conversationId}`, { message }, onEvent, signal)
}

/** Answer a Confirmation card: Confirm (`confirmed`) or Cancel. The rest of the turn
 * streams back like a reply. A card answered already is a 409. `soap` is the Doctor's
 * edited text on a Visit Note approval card: what gets saved. */
export function answerCard(
  conversationId: number,
  interruptId: string,
  confirmed: boolean,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
  soap?: SoapForm,
): Promise<void> {
  const body = { interrupt_id: interruptId, confirmed, ...(soap ? { soap } : {}) }
  return streamEvents(`/chat/${conversationId}/confirm`, body, onEvent, signal)
}

async function streamEvents(
  path: string,
  body: unknown,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await apiRequest(path, {
    method: 'POST',
    body: JSON.stringify(body),
    headers: { Accept: 'text/event-stream' },
    signal,
  })
  if (!response.ok) throw new ApiError(response.status, await readBody(response))
  if (!response.body) return

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    let chunk: ReadableStreamReadResult<string>
    try {
      chunk = await reader.read()
    } catch (error) {
      // The connection dropped mid-reply (MA-25); a deliberate stop is not an error.
      if (signal?.aborted) throw error
      throw new NetworkError()
    }
    const { done, value } = chunk
    if (done) break
    buffer += value.replace(/\r\n/g, '\n')
    let end: number
    while ((end = buffer.indexOf('\n\n')) !== -1) {
      const event = parseFrame(buffer.slice(0, end))
      buffer = buffer.slice(end + 2)
      if (event) onEvent(event)
    }
  }
}

function parseFrame(frame: string): ChatEvent | null {
  let name = 'message'
  const data: string[] = []
  for (const line of frame.split('\n')) {
    if (line.startsWith('event:')) name = line.slice(6).trim()
    else if (line.startsWith('data:')) data.push(line.slice(5).trimStart())
  }
  if (data.length === 0) return null
  return { event: name, ...JSON.parse(data.join('\n')) } as ChatEvent
}
