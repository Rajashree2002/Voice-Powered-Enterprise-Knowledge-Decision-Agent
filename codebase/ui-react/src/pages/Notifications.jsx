import { useEffect, useState } from 'react'
import { Bell, Check, Circle, FileText, Ticket, Wrench } from 'lucide-react'
import { Link, useOutletContext, useSearchParams } from 'react-router-dom'
import { api } from '../services/api'

const TYPES = {
  approval: { label: 'Approval requested', icon: Wrench, link: id => `/maintenance?task=${id}` },
  document: { label: 'Document ingested', icon: FileText, link: id => `/documents/${id}` },
  schedule: { label: 'Maintenance due', icon: Wrench, link: id => `/maintenance?task=${id}` },
  decision: { label: 'Maintenance decision', icon: Wrench, link: id => `/maintenance?task=${id}` },
  ticket: { label: 'Ticket assigned', icon: Ticket, link: id => `/tickets/${id}` },
}
const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeZone: 'UTC' })
const labelDate = date => dateFormat.format(new Date(`${date}T00:00:00Z`))

export default function Notifications() {
  const [params] = useSearchParams()
  return <Inbox key={params.toString()} params={params} />
}

function Inbox({ params }) {
  const { refreshNotifications } = useOutletContext()
  const [kind, setKind] = useState(() => Object.hasOwn(TYPES, params.get('kind')) ? params.get('kind') : '')
  const [status, setStatus] = useState(() => ['read', 'unread'].includes(params.get('status')) ? params.get('status') : 'all')
  const [mode, setMode] = useState(() => params.has('start_date') && params.has('end_date') ? 'custom' : 'default')
  const [start, setStart] = useState(() => params.get('start_date') || '')
  const [end, setEnd] = useState(() => params.get('end_date') || '')
  const [page, setPage] = useState(1)
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState(null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const valid = mode !== 'custom' || Boolean(start && end && start <= end)

  useEffect(() => {
    if (!valid) return
    const controller = new AbortController()
    setResult(null)
    setError('')
    api.notifications({
      status, page, ...(kind ? { kind } : {}),
      ...(mode === 'custom' ? { start_date: start, end_date: end } : {}),
    }, controller.signal).then(data => {
      if (controller.signal.aborted) return
      if (!data.notifications.length && page > 1) setPage(page - 1)
      else setResult(data)
    }).catch(problem => { if (!controller.signal.aborted) setError(problem.message) })
    return () => controller.abort()
  }, [kind, status, mode, start, end, page, revision, valid])

  async function toggle(item) {
    setBusy(item.id)
    setError('')
    try {
      await api.setNotificationRead(item.id, !item.read)
      if (status === 'all') {
        setResult(current => current && ({ ...current,
          notifications: current.notifications.map(row => row.id === item.id ? { ...row, read: !item.read } : row),
        }))
      } else setRevision(value => value + 1)
      refreshNotifications()
    } catch (problem) {
      setError(problem.message)
    } finally { setBusy('') }
  }

  function filter(setter, value) {
    setter(value)
    setPage(1)
  }

  return <div className="mx-auto max-w-5xl space-y-5 p-5 lg:p-8">
    <header>
      <h1 className="flex items-center gap-2 text-2xl font-semibold text-slate-100"><Bell size={22} /> Notifications</h1>
    </header>
    <div className="card flex flex-wrap items-end gap-3 p-4">
      <label className="text-sm text-slate-300">Type
        <select aria-label="Type" className="input mt-1" value={kind} onChange={e => filter(setKind, e.target.value)}>
          <option value="">All types</option>
          {Object.entries(TYPES).map(([key, type]) => <option key={key} value={key}>{type.label}</option>)}
        </select>
      </label>
      <label className="text-sm text-slate-300">Read status
        <select aria-label="Read status" className="input mt-1" value={status} onChange={e => filter(setStatus, e.target.value)}>
          <option value="all">All statuses</option><option value="unread">Unread</option><option value="read">Read</option>
        </select>
      </label>
      <label className="text-sm text-slate-300">Date range
        <select aria-label="Date range" className="input mt-1" value={mode} onChange={e => filter(setMode, e.target.value)}>
          <option value="default">7-day view</option><option value="custom">Custom range</option>
        </select>
      </label>
      {mode === 'custom' && <>
        <label className="text-sm text-slate-300">Start date
          <input className="input mt-1" type="date" value={start} max={end || undefined} onChange={e => filter(setStart, e.target.value)} />
        </label>
        <label className="text-sm text-slate-300">End date
          <input className="input mt-1" type="date" value={end} min={start || undefined} onChange={e => filter(setEnd, e.target.value)} />
        </label>
      </>}
    </div>
    {mode === 'default' && <p className="text-sm text-slate-400">Pending approvals, upcoming maintenance for the next 7 days, and activity from the last 7 days.</p>}
    {!valid && <p className="text-sm text-slate-400">Choose both dates in chronological order.</p>}
    {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
    {valid && !result && !error && <p role="status" className="text-sm text-slate-400">Loading notifications…</p>}
    {valid && result?.notifications.length === 0 && <p className="card p-5 text-slate-400">No notifications match these filters.</p>}
    {valid && result && <ul className="space-y-2">
      {result.notifications.map(item => {
        const type = TYPES[item.kind]
        const Icon = type.icon
        return <li key={item.id} className={`card flex flex-wrap items-center gap-3 p-4 ${item.read ? '' : 'border-brand-500/40'}`}>
          <Icon size={18} className={item.read ? 'text-slate-500' : 'text-brand-300'} />
          <div className="min-w-0 flex-1">
            <p className="text-xs text-slate-400">{type.label}{item.event_date ? ` · ${labelDate(item.event_date)}` : ''}</p>
            <Link to={type.link(item.target_id)} className="break-words font-medium text-slate-100 hover:underline">{item.title}</Link>
            {(item.state || item.detail) && <p className="break-words text-sm text-slate-400">
              {[item.state?.replaceAll('_', ' '), item.detail].filter(Boolean).join(' · ')}
            </p>}
          </div>
          <button type="button" className="btn-ghost text-xs" disabled={Boolean(busy)} onClick={() => toggle(item)}>
            {item.read ? <Circle size={14} /> : <Check size={14} />}
            {item.read ? 'Mark unread' : 'Mark read'}
          </button>
        </li>
      })}
    </ul>}
    {valid && result && (page > 1 || result.has_more) && <div className="flex items-center gap-3">
      <button className="btn-ghost" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</button>
      <span className="text-sm text-slate-400">Page {page}</span>
      <button className="btn-ghost" disabled={!result.has_more} onClick={() => setPage(page + 1)}>Next</button>
    </div>}
  </div>
}
