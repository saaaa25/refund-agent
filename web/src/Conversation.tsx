import type { Message } from './api.ts'

export function Conversation({ messages, customer }: { messages: Message[]; customer: string }) {
  return (
    <ol className="conversation" aria-label="Conversation">
      {messages.map((message, index) => (
        <li key={index} className={message.role}>
          <span className="from">{message.role === 'agent' ? 'Refund agent' : customer}</span>
          {message.content}
        </li>
      ))}
    </ol>
  )
}
