import { useEffect, useState } from 'react'
import { Link, useLocation, useNavigate, useOutletContext, useParams } from 'react-router-dom'
import { api } from '../services/api'

const categories = ['Plant', 'IT', 'Engineering', 'HR', 'Finance', 'Projects']

export function NewTicket() {
  const { state } = useLocation()
  const navigate = useNavigate()
  const { refreshNotifications } = useOutletContext()
  const [fields, setFields] = useState({
    subject: '', description: '', category: 'Plant', priority: 'medium', ...state?.ticketDraft,
  })
  const [submissionId] = useState(() => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
    byte.toString(16).padStart(2, '0')).join(''))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function change(event) {
    const { name, value } = event.target
    setFields(current => ({ ...current, [name]: value }))
  }

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const result = await api.submitTicket({ ...fields, submission_id: submissionId })
      refreshNotifications()
      navigate(`/tickets/${result.ticket_id}`, { replace: true })
    } catch (problem) {
      setError(problem.message)
      setBusy(false)
    }
  }

  return <div className="mx-auto max-w-2xl space-y-5 p-5 lg:p-8">
    <h1 className="text-2xl font-semibold text-slate-100">Raise ticket</h1>
    <form className="card space-y-4 p-5" onSubmit={submit}>
      <label className="block text-sm text-slate-300">Subject
        <input className="input mt-1" name="subject" value={fields.subject} onChange={change} required maxLength={160} />
      </label>
      <label className="block text-sm text-slate-300">Description
        <textarea className="input mt-1" name="description" value={fields.description} onChange={change} rows={4} required maxLength={2000} />
      </label>
      <div className="grid grid-cols-2 gap-3">
        <label className="text-sm text-slate-300">Category
          <select aria-label="Category" className="input mt-1" name="category" value={fields.category} onChange={change}>
            {categories.map(category => <option key={category}>{category}</option>)}
          </select>
        </label>
        <label className="text-sm text-slate-300">Priority
          <select aria-label="Priority" className="input mt-1" name="priority" value={fields.priority} onChange={change}>
            <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
          </select>
        </label>
      </div>
      {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
      <div className="flex gap-2">
        <button type="submit" className="btn-primary" disabled={busy}>{busy ? 'Submitting…' : 'Submit ticket'}</button>
        <Link to="/tickets" className="btn-ghost">Cancel</Link>
      </div>
    </form>
  </div>
}

export function TicketDetail() {
  const { ticketId } = useParams()
  const [ticket, setTicket] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setTicket(null)
    setError('')
    api.ticketDetail(ticketId).then(row => { if (active) setTicket(row) })
      .catch(problem => { if (active) setError(problem.message) })
    return () => { active = false }
  }, [ticketId])
  return <div className="mx-auto max-w-3xl space-y-5 p-5 lg:p-8">
    <Link to="/tickets/mine" className="btn-ghost">My tickets</Link>
    {error && <p role="alert" className="text-red-300">{error}</p>}
    {!ticket && !error && <p role="status" className="text-slate-400">Loading ticket…</p>}
    {ticket && <article className="card space-y-3 p-5">
      <p className="break-all text-sm text-slate-400">{ticket.ticket_id}</p>
      <h1 className="break-words text-2xl font-semibold text-slate-100">{ticket.subject}</h1>
      <p className="text-sm text-slate-400">{ticket.category} · {ticket.priority} priority · {ticket.status}</p>
      {ticket.assignee_name && <p className="text-sm text-slate-300">Assigned to {ticket.assignee_name}</p>}
      <p className="whitespace-pre-wrap break-words text-slate-200">{ticket.description}</p>
      {ticket.resolution && <div><h2 className="font-medium text-slate-100">Resolution</h2>
        <p className="whitespace-pre-wrap break-words text-slate-300">{ticket.resolution}</p></div>}
    </article>}
  </div>
}

export function MyTickets() {
  const [page, setPage] = useState(1)
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setData(null)
    setError('')
    api.myTickets(page).then(rows => { if (active) setData(rows) })
      .catch(problem => { if (active) setError(problem.message) })
    return () => { active = false }
  }, [page])
  return <div className="mx-auto max-w-4xl space-y-5 p-5 lg:p-8">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <h1 className="text-2xl font-semibold text-slate-100">My tickets</h1>
      <div className="flex gap-2"><Link to="/tickets" className="btn-ghost">Search tickets</Link>
        <Link to="/tickets/new" className="btn-primary">Raise ticket</Link></div>
    </header>
    {error && <p role="alert" className="text-red-300">{error}</p>}
    {!data && !error && <p role="status" className="text-slate-400">Loading tickets…</p>}
    {data?.tickets.length === 0 && <p className="card p-4 text-slate-400">You have no submitted or assigned tickets.</p>}
    <ul className="space-y-2">{data?.tickets.map(row => <li key={row.ticket_id} className="card p-4">
      <Link to={`/tickets/${row.ticket_id}`} className="break-words font-medium text-slate-100 hover:underline">{row.subject}</Link>
      <p className="text-sm text-slate-400">{row.assigned_to_me ? 'Assigned to you' : 'Submitted by you'} · {row.category} · {row.status}</p>
    </li>)}</ul>
    {data && (page > 1 || data.has_more) && <div className="flex gap-2">
      <button className="btn-ghost" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</button>
      <button className="btn-ghost" disabled={!data.has_more} onClick={() => setPage(page + 1)}>Next</button>
    </div>}
  </div>
}
