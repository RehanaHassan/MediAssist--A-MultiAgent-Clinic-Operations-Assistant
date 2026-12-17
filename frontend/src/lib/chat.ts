/**
 * The chat API (MA-18): saved Conversations and one streamed turn per message.
 *
 * POST /chat/{id} answers with Server-Sent Events. EventSource can't send a body or the
 * Authorization header, so the stream is read from fetch.
 */
import { ApiError, api, apiRequest, readBody } from '@/lib/api'

export type Conversation = { id: number; title: string; created_at: string }

export type StoredMessage = { role: 'user' | 'assistant'; text: string; agent: string | null }

export type ConversationDetail = Conversation & { messages: StoredMessage[] }

/** Every event the backend streams; `text_delta` pieces are replaced by `final_text`. */
export type ChatEvent =
  | { event: 'agent_step'; agent: string; label: string }
  | { event: 'text_delta'; agent: string; text: string }
  | { event: 'tool_call'; agent: string; tool: string; call_id: string }
  | { event: 'tool_result'; agent: string; tool: string; call_id: string; ok: boolean }
  | { event: 'citation'; [key: string]: unknown }
  | { event: 'confirmation_card'; interrupt_id: string; [key: string]: unknown }
  | { event: 'final_text'; agent: string | null; text: string }
  | { event: 'error'; code: string; message: string }

export const listConversations = () => api.get<Conversation[]>('/conversations')
export const startConversation = () => api.post<Conversation>('/conversations')
export const getConversation = (id: number) => api.get<ConversationDetail>(`/conversations/${id}`)

/** Send one message and call `onEvent` for each event as it arrives. */
export async function sendMessage(
  conversationId: number,
  message: string,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await apiRequest(`/chat/${conversationId}`, {
    method: 'POST',
    body: JSON.stringify({ message }),
    headers: { Accept: 'text/event-stream' },
    signal,
  })
  if (!response.ok) throw new ApiError(response.status, await readBody(response))
  if (!response.body) return

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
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
