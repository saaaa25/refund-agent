import { useState } from 'react'
import { type Metrics, request, type Review, type Ticket, type TicketEvent, type TicketSummary, usePoll, type Verdict } from './api.ts'
import { Badge } from './App.tsx'
import { Conversation } from './Conversation.tsx'
import { CUSTOMERS, delivery, describe, dollars } from './format.ts'

type Props = { user: string; ticketId: number | null; open: (ticket: number | null) => void }

export function Reviewer({ user, ticketId, open }: Props) {
  const reviews = usePoll<Review[]>(user, '/reviews')
  const tickets = usePoll<TicketSummary[]>(user, '/tickets')
  const metrics = usePoll<Metrics>(user, '/metrics/summary')
  const waiting = new Set(reviews.data?.map((review) => review.ticket_id))
  const summary = tickets.data?.find((ticket) => ticket.id === ticketId)
  const review = reviews.data?.find((item) => item.ticket_id === ticketId)

  const list = (items: TicketSummary[]) => (
    <ul className="list">
      {items.map((item) => (
        <li key={item.id}>
          <button aria-current={item.id === ticketId} onClick={() => open(item.id)}>
            <span className="quiet">
              {item.id} · {CUSTOMERS[item.customer_id]}
            </span>
            <span className="line">{item.message}</span>
            <Badge status={item.status} />
          </button>
        </li>
      ))}
    </ul>
  )

  return (
    <>
      {metrics.data && <MetricsBar metrics={metrics.data} />}
      <main>
        <nav>
          <h2>Waiting for you ({waiting.size})</h2>
          {reviews.data?.length === 0 && <p className="quiet">Nothing to review.</p>}
          {list(tickets.data?.filter((ticket) => waiting.has(ticket.id)) ?? [])}
          <h2>Other requests</h2>
          {list(tickets.data?.filter((ticket) => !waiting.has(ticket.id)) ?? [])}
        </nav>
        <section aria-label="Request">
          {tickets.error && <p role="alert">{tickets.error}</p>}
          {!ticketId && <p className="quiet">Pick a request on the left.</p>}
          {ticketId && (
            <>
              <div className="top">
                <h2>
                  Request {ticketId}
                  {summary && ` from ${CUSTOMERS[summary.customer_id]}`}
                </h2>
                {summary && <Badge status={summary.status} />}
              </div>
              {review && <ReviewPanel key={review.decision_id} user={user} review={review} done={reviews.refresh} />}
              <Details key={ticketId} user={user} ticketId={ticketId} />
            </>
          )}
        </section>
      </main>
    </>
  )
}

function MetricsBar({ metrics }: { metrics: Metrics }) {
  const total = Object.values(metrics.tickets).reduce((sum, count) => sum + count, 0)
  const entries = [
    ['Requests', total],
    ['Refunds paid', `${metrics.refunds} (${dollars(metrics.refunded_cents)})`],
    ['Refused', metrics.tickets.refused ?? 0],
    ['Crashes recovered', metrics.crashes_recovered],
    ['Model calls', `${metrics.model_calls} ($${metrics.cost_usd.toFixed(4)})`],
    ['Model latency, median / p95', `${metrics.median_latency_ms ?? '–'} / ${metrics.p95_latency_ms ?? '–'} ms`],
  ]
  return (
    <dl className="metrics" aria-label="Metrics">
      {entries.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function ReviewPanel({ user, review, done }: { user: string; review: Review; done: () => Promise<void> }) {
  const [note, setNote] = useState('')
  const [problem, setProblem] = useState('')
  const [sending, setSending] = useState(false)
  // An approved or automatic refund only comes back here if its payment did not go through.
  const isRetry = review.verdict === 'approved' || review.outcome === 'refund'

  async function send(path: string, body: object) {
    setSending(true)
    setProblem('')
    try {
      await request(user, path, body)
    } catch (error) {
      setProblem((error as Error).message)
    }
    await done()
    setSending(false)
  }

  const decide = (verdict: Verdict) => send(`/reviews/${review.decision_id}`, { verdict, note: note.trim() || null })

  const { order } = review
  return (
    <div className="review">
      <div className="proposal">
        <div>
          <span className="quiet">{isRetry ? 'Payment did not go through' : 'Proposed refund'}</span>
          <strong className="amount">{review.amount_cents ? dollars(review.amount_cents) : 'No amount'}</strong>
          {review.items.length > 0 && <span>{review.items.join(', ')}</span>}
        </div>
        <p>{review.can_retry ? 'The agent could not finish, for example because the language model was unavailable.' : review.reason}</p>
      </div>
      {review.can_retry && (
        <div className="actions">
          <button className="primary" disabled={sending} onClick={() => send(`/tickets/${review.ticket_id}/retry`, {})}>
            Try again
          </button>
        </div>
      )}
      {order && (
        <p>
          <strong>Order {order.id}</strong>: {order.items.map((item) => `${item.name} ${dollars(item.price_cents)}${item.final_sale ? ' (final sale)' : ''}`).join(', ')}, shipping{' '}
          {dollars(order.shipping_cents)}. Paid {dollars(order.paid_cents)}. {delivery(order)}.
        </p>
      )}
      {review.policy.map((section) => (
        <p key={section.id} className="policy">
          <strong>
            {section.id} {section.title}.
          </strong>{' '}
          {section.text}
        </p>
      ))}
      {review.allowed.length > 0 && (
        <div className="actions">
          {!review.verdict && (
            <input aria-label="Internal note" placeholder="Internal note (optional)" value={note} maxLength={1000} onChange={(event) => setNote(event.target.value)} />
          )}
          {review.allowed.includes('approved') && (
            <button className="primary" disabled={sending} onClick={() => decide('approved')}>
              {isRetry ? 'Try the payment again' : `Approve ${dollars(review.amount_cents!)}`}
            </button>
          )}
          {review.allowed.includes('rejected') && (
            <button disabled={sending} onClick={() => decide('rejected')}>
              Reject
            </button>
          )}
        </div>
      )}
      {problem && <p role="alert">{problem}</p>}
    </div>
  )
}

function Details({ user, ticketId }: { user: string; ticketId: number }) {
  const ticket = usePoll<Ticket>(user, `/tickets/${ticketId}`)
  const events = usePoll<TicketEvent[]>(user, `/tickets/${ticketId}/events`)
  const start = events.data?.[0] && Date.parse(events.data[0].created_at)
  return (
    <>
      {ticket.error && <p role="alert">{ticket.error}</p>}
      {ticket.data && <Conversation messages={ticket.data.messages} customer="Customer" />}
      <h2>Timeline</h2>
      <ol className="timeline" aria-label="Timeline">
        {events.data?.map((event) => {
          const line = describe(event)
          return (
            <li key={event.id} className={line.kind}>
              <time dateTime={event.created_at}>+{((Date.parse(event.created_at) - start!) / 1000).toFixed(1)} s</time>
              <span>
                {line.title}
                {line.detail && <small>{line.detail}</small>}
              </span>
            </li>
          )
        })}
      </ol>
    </>
  )
}
