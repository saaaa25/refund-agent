import type { Order, Status, TicketEvent } from './api.ts'

/** The fictional customers from seed_data.py. */
export const CUSTOMERS: Record<number, string> = {
  1: 'Maya Lindqvist',
  2: 'Tomas Okafor',
  3: 'Priya Castellanos',
  4: 'Jonah Whitlock',
  5: 'Elif Moreau',
}

export const dollars = (cents: number) => `$${(cents / 100).toFixed(2)}`

export const STATUS: Record<Status, string> = {
  processing: 'Working on it',
  waiting_customer: 'Waiting for customer',
  waiting_review: 'Waiting for reviewer',
  refunded: 'Refunded',
  refused: 'Refused',
}

/** The same states, as the customer sees them. */
export const CUSTOMER_STATUS: Record<Status, string> = {
  ...STATUS,
  waiting_customer: 'Your answer needed',
  waiting_review: 'Being checked',
}

export function delivery(order: Order): string {
  if (!order.delivered_at) return 'Not delivered yet'
  // Calendar days in UTC, as in the policy.
  const day = (date: Date) => Math.floor(date.getTime() / 86_400_000)
  const days = day(new Date()) - day(new Date(order.delivered_at))
  return days === 0 ? 'Delivered today' : `Delivered ${days} day${days === 1 ? '' : 's'} ago`
}

const NODES: Record<string, string> = {
  intake: 'Read the message',
  identify_order: 'Looked up the order',
  retrieve_policy: 'Found the relevant policy',
  assess: 'Classified the reason',
  decide: 'Applied the rules',
  ask_customer: 'Asked the customer',
  await_approval: 'Resumed after the review',
  execute_refund: 'Called the payments service',
  confirm: 'Recorded the payment',
  notify: 'Replied to the customer',
}

type Line = { kind: 'step' | 'model' | 'decision' | 'trouble' | 'recovery' | 'person'; title: string; detail?: string }

/** One line of the timeline. */
export function describe({ type, payload: p }: TicketEvent): Line {
  switch (type) {
    case 'node':
      return { kind: 'step', title: NODES[p.node] ?? p.node, detail: p.node }
    case 'model_call':
      return {
        kind: 'model',
        title: `Model call for ${p.node}`,
        detail: `${p.model}, ${p.latency_ms} ms, ${p.input_tokens + p.output_tokens} tokens, $${p.cost_usd.toFixed(4)}`,
      }
    case 'assessment':
      return { kind: 'model', title: `Reason: ${p.reason.replace('_', ' ')}`, detail: `confidence ${p.confidence}` }
    case 'decision':
      return {
        kind: 'decision',
        title: `Rules decided: ${p.outcome.replace('_', ' ')}${p.amount_cents ? ` ${dollars(p.amount_cents)}` : ''}`,
        detail: `${p.reason} Policy ${p.policy_refs.join(', ')}.`,
      }
    case 'review':
      return { kind: 'person', title: `Reviewer ${p.verdict} it`, detail: p.note ?? undefined }
    case 'retry':
      return { kind: 'person', title: 'Reviewer started it again' }
    case 'job_recovered':
      return {
        kind: 'recovery',
        title: 'Recovered from a crash',
        detail: `The last worker stopped without finishing. Attempt ${p.attempt} continues from the last saved step.`,
      }
    case 'job_retry_scheduled':
      return { kind: 'trouble', title: `Attempt ${p.attempt} failed`, detail: `${p.error}. Next try in ${p.delay} s.` }
    case 'job_gave_up':
      return { kind: 'trouble', title: `Gave up after ${p.attempts} attempts`, detail: 'Handed to a reviewer.' }
    case 'payment_rejected':
      return { kind: 'trouble', title: 'The payments service said no', detail: p.code }
    case 'duplicate_refund':
      return { kind: 'trouble', title: 'Already refunded by another request', detail: 'Nothing was paid.' }
    case 'job_done':
      return { kind: 'step', title: 'Done for now' }
    default:
      return { kind: 'step', title: type }
  }
}
