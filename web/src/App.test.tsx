import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import type { Review } from './api.ts'
import { App } from './App.tsx'
import { delivery, describe as line } from './format.ts'

type Sent = { method: string; path: string; user: string; body?: any }
let answers: Record<string, unknown>
let sent: Sent[]

const NOW = new Date().toISOString()
const summary = { id: 7, customer_id: 1, order_id: 1002, status: 'waiting_review', updated_at: NOW, message: 'Broken headphones' }
const message = { role: 'customer', content: 'Broken headphones <b>now</b>', created_at: NOW }
const review: Review = {
  ticket_id: 7, decision_id: 3, outcome: 'escalate', amount_cents: 12000, items: ['Wireless headphones'],
  reason: 'The amount is above the automatic limit.', verdict: null, allowed: ['approved', 'rejected'], can_retry: false, order: null,
  policy: [{ id: '3.1', title: 'Larger refunds', text: 'Anything above 50.00 USD needs a reviewer.' }],
}

beforeEach(() => {
  sent = []
  answers = {
    'GET /tickets': [summary],
    'GET /tickets/7': { id: 7, order_id: 1002, status: 'waiting_review', messages: [message] },
    'GET /tickets/7/events': [],
    'GET /orders': [{ id: 1001, status: 'delivered', delivered_at: NOW, shipping_cents: 500, paid_cents: 2300, items: [{ name: 'Ceramic mug', price_cents: 1800, final_sale: false }] }],
    'GET /reviews': [review],
  }
  vi.stubGlobal('fetch', async (url: string, options: RequestInit) => {
    const path = url.replace('/api', '')
    const user = new Headers(options.headers).get('X-Demo-User')!
    sent.push({ method: options.method!, path, user, body: options.body && JSON.parse(options.body as string) })
    const answer = answers[`${options.method} ${path}`]
    return answer === undefined ? Response.json({ detail: 'not found' }, { status: 404 }) : Response.json(answer)
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

function show(hash: string) {
  location.hash = hash
  render(<App />)
}

const posts = () => sent.filter((request) => request.method === 'POST')

test('a customer opens a request from an order', async () => {
  answers['POST /tickets'] = { id: 7 }
  show('#/customer-1')
  fireEvent.click(await screen.findByRole('button', { name: 'Report broken' }))
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(location.hash).toBe('#/customer-1/7'))
  expect(posts()).toEqual([
    { method: 'POST', path: '/tickets', user: 'customer-1', body: { message: 'The "Ceramic mug" from order 1001 arrived broken.' } },
  ])
  // While a reviewer decides there is nothing to type.
  expect(await screen.findByText(/A colleague is checking/)).toBeTruthy()
  expect(screen.queryByRole('textbox')).toBeNull()
})

test('a customer answers a question', async () => {
  answers['GET /tickets/7'] = { id: 7, order_id: null, status: 'waiting_customer', messages: [message] }
  answers['POST /tickets/7/messages'] = null
  show('#/customer-1/7')
  fireEvent.change(await screen.findByRole('textbox'), { target: { value: 'Order 1002' } })
  fireEvent.click(screen.getByRole('button', { name: 'Send' }))
  await waitFor(() => expect(posts()[0]?.body).toEqual({ message: 'Order 1002' }))
})

test('customer text is shown as text, never as HTML', async () => {
  show('#/customer-1/7')
  expect(await screen.findByText('Broken headphones <b>now</b>')).toBeTruthy()
})

test('a reviewer sees the amount, reason and policy, and approves', async () => {
  answers['POST /reviews/3'] = { verdict: 'approved', note: null }
  show('#/reviewer/7')
  fireEvent.click(await screen.findByRole('button', { name: 'Approve $120.00' }))
  expect(screen.getByText(/above the automatic limit/)).toBeTruthy()
  expect(screen.getByText(/needs a reviewer/)).toBeTruthy()
  await waitFor(() => expect(posts()).toEqual([{ method: 'POST', path: '/reviews/3', user: 'reviewer', body: { verdict: 'approved', note: null } }]))
})

const LIMITED: [string, Partial<Review>, string[]][] = [
  ['only rejecting without an amount', { amount_cents: null, allowed: ['rejected'] }, ['Reject']],
  ['a retry after a failed payment', { verdict: 'approved', allowed: ['approved'] }, ['Try the payment again']],
  ['trying again if the agent never decided', { decision_id: null, outcome: null, reason: null, amount_cents: null, allowed: [], can_retry: true }, ['Try again']],
]

test.each(LIMITED)('a reviewer is offered %s', async (_, changes, buttons) => {
  answers['GET /reviews'] = [{ ...review, ...changes }]
  show('#/reviewer/7')
  const amount = await screen.findByText(changes.amount_cents === null ? 'No amount' : '$120.00')
  const panel = amount.closest('.review') as HTMLElement
  expect(within(panel).queryAllByRole('button').map((button) => button.textContent)).toEqual(buttons)
})

test('a reviewer restarts a request after an outage', async () => {
  answers['GET /reviews'] = [{ ...review, decision_id: null, outcome: null, reason: null, amount_cents: null, allowed: [], can_retry: true }]
  answers['POST /tickets/7/retry'] = null
  show('#/reviewer/7')
  fireEvent.click(await screen.findByRole('button', { name: 'Try again' }))
  await waitFor(() => expect(posts()).toMatchObject([{ path: '/tickets/7/retry', user: 'reviewer' }]))
})

test('switching users never shows the data of the one before', async () => {
  show('#/customer-1/7')
  await screen.findByText('Broken headphones <b>now</b>')
  answers = {}
  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'customer-2' } })
  await waitFor(() => expect(screen.queryByText(/Broken headphones/)).toBeNull())
  expect(sent.at(-1)!.user).toBe('customer-2')
})

test('the timeline explains a crash recovery', () => {
  const event = { id: 1, type: 'job_recovered', payload: { job_id: 1, attempt: 2 }, created_at: NOW }
  expect(line(event)).toMatchObject({ kind: 'recovery', title: 'Recovered from a crash' })
})

test('delivery is counted in UTC days, as in the policy', () => {
  const order = { id: 1, status: 'delivered', shipping_cents: 0, paid_cents: 0, items: [] }
  const yesterday = new Date(Date.now() - 86_400_000).toISOString()
  expect(delivery({ ...order, delivered_at: NOW })).toBe('Delivered today')
  expect(delivery({ ...order, delivered_at: yesterday })).toBe('Delivered 1 day ago')
  expect(delivery({ ...order, delivered_at: null })).toBe('Not delivered yet')
})
