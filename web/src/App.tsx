import { useEffect, useState } from 'react'
import type { Status } from './api.ts'
import { Customer } from './Customer.tsx'
import { CUSTOMERS, STATUS } from './format.ts'
import { Reviewer } from './Reviewer.tsx'

export function Badge({ status, labels = STATUS }: { status: Status; labels?: Record<Status, string> }) {
  return <span className={`badge ${status}`}>{labels[status]}</span>
}

/** The address bar holds the user and the open ticket, such as #/customer-1/12, so a reload keeps both. */
function useLocation() {
  const [hash, setHash] = useState(location.hash)
  useEffect(() => {
    const update = () => setHash(location.hash)
    window.addEventListener('hashchange', update)
    return () => window.removeEventListener('hashchange', update)
  }, [])
  const [, user = '', ticket] = hash.split('/')
  const id = Number(user.replace('customer-', ''))
  return { customerId: id in CUSTOMERS ? id : user === 'reviewer' ? null : 1, ticketId: Number(ticket) || null }
}

export function App() {
  const { customerId, ticketId } = useLocation()
  const user = customerId ? `customer-${customerId}` : 'reviewer'
  const open = (ticket: number | null) => (location.hash = ticket ? `/${user}/${ticket}` : `/${user}`)

  return (
    <>
      <header>
        <h1>Refund desk</h1>
        <label>
          View as
          <select value={user} onChange={(event) => (location.hash = `/${event.target.value}`)}>
            <optgroup label="Customers">
              {Object.entries(CUSTOMERS).map(([id, name]) => (
                <option key={id} value={`customer-${id}`}>
                  {name}
                </option>
              ))}
            </optgroup>
            <optgroup label="Staff">
              <option value="reviewer">Reviewer</option>
            </optgroup>
          </select>
        </label>
        <span className="note">Demo with invented people and money</span>
      </header>
      {customerId ? (
        <Customer key={user} user={user} ticketId={ticketId} open={open} />
      ) : (
        <Reviewer user={user} ticketId={ticketId} open={open} />
      )}
    </>
  )
}
