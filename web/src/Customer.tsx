import { type FormEvent, useState } from 'react'
import { type Order, request, type Ticket, type TicketSummary, usePoll } from './api.ts'
import { Badge } from './App.tsx'
import { Conversation } from './Conversation.tsx'
import { CUSTOMER_STATUS, delivery, dollars } from './format.ts'

type Props = { user: string; ticketId: number | null; open: (ticket: number | null) => void }

export function Customer({ user, ticketId, open }: Props) {
  const tickets = usePoll<TicketSummary[]>(user, '/tickets')
  const orders = usePoll<Order[]>(user, '/orders')
  const ticket = usePoll<Ticket>(user, ticketId ? `/tickets/${ticketId}` : null)
  const [draft, setDraft] = useState('')
  const [problem, setProblem] = useState('')
  const [sending, setSending] = useState(false)

  const status = ticket.data?.status
  const canWrite = !ticketId || status === 'waiting_customer'

  async function send(event: FormEvent) {
    event.preventDefault()
    setSending(true)
    setProblem('')
    try {
      if (ticketId) {
        await request(user, `/tickets/${ticketId}/messages`, { message: draft })
        await ticket.refresh()
      } else {
        open((await request<{ id: number }>(user, '/tickets', { message: draft })).id)
      }
      setDraft('')
    } catch (error) {
      setProblem((error as Error).message)
    } finally {
      setSending(false)
    }
  }

  function startWith(text: string) {
    open(null)
    setDraft(text)
    setProblem('')
  }

  return (
    <main>
      <nav>
        <button className="primary wide" onClick={() => startWith('')}>
          New request
        </button>
        <h2>Your requests</h2>
        {tickets.data?.length === 0 && <p className="quiet">None yet.</p>}
        <ul className="list">
          {tickets.data?.map((item) => (
            <li key={item.id}>
              <button aria-current={item.id === ticketId} onClick={() => open(item.id)}>
                <span className="line">{item.message}</span>
                <Badge status={item.status} labels={CUSTOMER_STATUS} />
              </button>
            </li>
          ))}
        </ul>
        <h2>Your orders</h2>
        <ul className="orders">
          {orders.data?.map((order) => (
            <li key={order.id}>
              <strong>Order {order.id}</strong> <span className="quiet">{delivery(order)}</span>
              {order.items.map((item) => (
                <div key={item.name} className="item">
                  <span>
                    {item.name} {item.final_sale && <em>final sale</em>}
                  </span>
                  <span>{dollars(item.price_cents)}</span>
                  <button className="link" onClick={() => startWith(`The "${item.name}" from order ${order.id} arrived broken.`)}>
                    Report broken
                  </button>
                </div>
              ))}
            </li>
          ))}
        </ul>
      </nav>

      <section className="chat" aria-label="Chat">
        <div className="top">
          <h2>{ticketId ? `Request ${ticketId}` : 'What went wrong?'}</h2>
          {status && <Badge status={status} labels={CUSTOMER_STATUS} />}
        </div>
        {!ticketId && (
          <p className="quiet">
            Write in your own words, with the order number if you have it. Or pick “Report broken” next to an item.
          </p>
        )}
        {ticket.data && <Conversation messages={ticket.data.messages} customer="You" />}
        {status === 'processing' && <p className="quiet working">The agent is working on your request…</p>}
        {status === 'waiting_review' && <p className="quiet">A colleague is checking your request. The answer will appear here.</p>}
        {(problem || ticket.error || tickets.error) && <p role="alert">{problem || ticket.error || tickets.error}</p>}
        {canWrite && (
          <form onSubmit={send}>
            <textarea
              aria-label="Your message"
              value={draft}
              maxLength={4000}
              rows={3}
              onChange={(event) => setDraft(event.target.value)}
            />
            <button className="primary" disabled={sending || !draft.trim()}>
              Send
            </button>
          </form>
        )}
      </section>
    </main>
  )
}
