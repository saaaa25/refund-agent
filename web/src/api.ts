import { useCallback, useEffect, useRef, useState } from 'react'

export type Status = 'processing' | 'waiting_customer' | 'waiting_review' | 'refunded' | 'refused'
export type Message = { role: 'customer' | 'agent'; content: string; created_at: string }
export type Ticket = { id: number; order_id: number | null; status: Status; messages: Message[] }
export type TicketSummary = {
  id: number
  customer_id: number
  order_id: number | null
  status: Status
  updated_at: string
  message: string
}
export type Order = {
  id: number
  status: string
  delivered_at: string | null
  shipping_cents: number
  paid_cents: number
  items: { name: string; price_cents: number; final_sale: boolean }[]
}
export type Verdict = 'approved' | 'rejected'
export type Review = {
  ticket_id: number
  decision_id: number | null
  outcome: string | null
  amount_cents: number | null
  items: string[]
  reason: string | null
  verdict: Verdict | null
  allowed: Verdict[]
  can_retry: boolean
  order: Order | null
  policy: { id: string; title: string; text: string }[]
}
export type TicketEvent = { id: number; type: string; payload: Record<string, any>; created_at: string }
export type Metrics = {
  tickets: Partial<Record<Status, number>>
  refunds: number
  refunded_cents: number
  crashes_recovered: number
  model_calls: number
  cost_usd: number
  median_latency_ms: number | null
  p95_latency_ms: number | null
}

/** Sends JSON if there is a body. The web server turns the user into a login token. */
export async function request<T>(user: string, path: string, body?: object): Promise<T> {
  const response = await fetch(`/api${path}`, {
    method: body ? 'POST' : 'GET',
    headers: { 'X-Demo-User': user, ...(body && { 'Content-Type': 'application/json' }) },
    body: body && JSON.stringify(body),
  })
  const answer = await response.json().catch(() => null)
  if (!response.ok) {
    throw new Error(typeof answer?.detail === 'string' ? answer.detail : `The server answered ${response.status}.`)
  }
  return answer
}

/** Fetches now and every second after that. Data of another user or path is never returned. */
export function usePoll<T>(user: string, path: string | null) {
  const key = `${user} ${path}`
  const [state, setState] = useState<{ key: string; data?: T; error?: string }>({ key })
  const wanted = useRef(key)

  const refresh = useCallback(async () => {
    if (!path) return
    try {
      const data = await request<T>(user, path)
      // An answer that arrives after the user moved on is dropped.
      if (wanted.current === key) setState({ key, data })
    } catch (error) {
      // Keep what is on screen: a restart of the server is part of the demo.
      if (wanted.current !== key) return
      setState((old) => ({ key, data: old.key === key ? old.data : undefined, error: (error as Error).message }))
    }
  }, [key])

  useEffect(() => {
    wanted.current = key
    let timer = 0
    let stopped = false
    const loop = async () => {
      await refresh()
      if (!stopped) timer = window.setTimeout(loop, 1000)
    }
    loop()
    return () => {
      stopped = true
      window.clearTimeout(timer)
    }
  }, [refresh])

  const current = state.key === key ? state : undefined
  return { data: current?.data, error: current?.error, refresh }
}
