import { useEffect, useState } from 'react'
import { CalendarDays, ChevronLeft, ChevronRight, Plus } from 'lucide-react'
import { Link, useOutletContext, useSearchParams } from 'react-router-dom'
import { api } from '../services/api'

const VIEWS = { open: 'Open', pending: 'Pending approval', overdue: 'Overdue', completed: 'Completed', cancelled: 'Cancelled', all: 'All' }
const LABELS = { scheduled: 'Scheduled', in_progress: 'In progress', completed: 'Completed', cancelled: 'Cancelled' }
const STATUS_COLORS = {
  scheduled: 'bg-blue-500/15 text-blue-300',
  in_progress: 'bg-amber-500/15 text-amber-300',
  completed: 'bg-emerald-500/15 text-emerald-300',
  cancelled: 'bg-slate-700 text-slate-300',
  overdue: 'bg-red-500/15 text-red-300',
}
const UPDATE_ACTIONS = { start: 'Start work', complete: 'Complete task' }

function dateLabel(date) {
  return new Date(date).toLocaleDateString(undefined, { dateStyle: 'medium', timeZone: 'UTC' })
}

function TaskForm({ task, assignees, busy, onSave, onClose }) {
  const [draft, setDraft] = useState(task)
  const change = field => event => setDraft(current => ({ ...current, [field]: event.target.value }))

  function submit(event) {
    event.preventDefault()
    onSave({
      asset: draft.asset, title: draft.title, details: draft.details, kind: draft.kind,
      due_date: draft.due_date, assigned_to: draft.assigned_to,
      repeat_days: draft.kind === 'preventive' && draft.repeat_days ? Number(draft.repeat_days) : null,
    }, draft.task_id)
  }

  return <form onSubmit={submit} className="card space-y-4 p-5">
    <h2 className="font-semibold text-white">{draft.task_id ? 'Edit maintenance task' : 'Schedule maintenance'}</h2>
    <fieldset disabled={busy} className="grid grid-cols-1 gap-4 sm:grid-cols-2">
      <label className="text-sm text-slate-300">Task type
        <select className="input mt-1" value={draft.kind} onChange={change('kind')}>
          <option value="preventive">Preventive maintenance</option>
          <option value="corrective">Corrective maintenance</option>
        </select>
      </label>
      <label className="text-sm text-slate-300">Machine or asset
        <input autoFocus required maxLength={120} className="input mt-1" value={draft.asset} onChange={change('asset')} />
      </label>
      <label className="text-sm text-slate-300 sm:col-span-2">Task title
        <input required maxLength={160} className="input mt-1" value={draft.title} onChange={change('title')} />
      </label>
      <label className="text-sm text-slate-300">Assigned to
        <select required className="input mt-1" value={draft.assigned_to} onChange={change('assigned_to')}>
          <option value="">Select a maintenance worker</option>
          {assignees.map(person => <option key={person.user_id} value={person.user_id}>{person.username}</option>)}
        </select>
      </label>
      <label className="text-sm text-slate-300">Due date
        <input required type="date" className="input mt-1 [color-scheme:dark]" value={draft.due_date} onChange={change('due_date')} />
      </label>
      {draft.kind === 'preventive' && <label className="text-sm text-slate-300">Repeat every (days)
        <input type="number" min={1} max={366} placeholder="Leave blank for one-time work"
          className="input mt-1" value={draft.repeat_days ?? ''} onChange={change('repeat_days')} />
      </label>}
      <label className="text-sm text-slate-300 sm:col-span-2">Details
        <textarea rows={3} maxLength={2000} className="input mt-1" value={draft.details} onChange={change('details')} />
      </label>
    </fieldset>
    <div className="flex gap-2">
      <button type="submit" disabled={busy} className="btn-primary">{draft.task_id ? 'Save changes' : 'Schedule task'}</button>
      <button type="button" onClick={onClose} disabled={busy} className="btn-ghost">Cancel</button>
    </div>
  </form>
}

function TaskItem({ task, today, planner, reviewer, busy, onEdit, onUpdate, onReview }) {
  const [action, setAction] = useState('')
  const [note, setNote] = useState('')
  const [history, setHistory] = useState(null)
  const [historyError, setHistoryError] = useState('')
  const open = task.status === 'scheduled' || task.status === 'in_progress'
  const overdue = open && task.due_date < today
  const pending = task.update_status === 'pending'
  const reviewing = action === 'approved' || action === 'rejected'

  function loadHistory() {
    setHistoryError('')
    api.maintenanceTaskHistory(task.task_id).then(result => setHistory(result.updates))
      .catch(problem => setHistoryError(problem.message))
  }

  return <article className="card space-y-3 p-4 sm:p-5">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <h3 className="break-words font-semibold text-white">{task.title}</h3>
        <p className="text-sm text-slate-400">
          {task.asset} · {task.kind === 'preventive' ? 'Preventive' : 'Corrective'}
          {task.repeat_days ? ` · Every ${task.repeat_days} days` : ''}
        </p>
      </div>
      <div className="flex flex-wrap gap-1.5">
        <span className={`badge ${STATUS_COLORS[task.status]}`}>{LABELS[task.status]}</span>
        {overdue && <span className={`badge ${STATUS_COLORS.overdue}`}>Overdue</span>}
      </div>
    </div>
    <div className="flex flex-wrap gap-x-5 gap-y-1 text-sm text-slate-300">
      <span className="inline-flex items-center gap-1.5"><CalendarDays size={14} /> Due {dateLabel(task.due_date)}</span>
      <span>{task.assignee_name}</span>
      <span>{task.department}</span>
    </div>
    {task.details && <p className="whitespace-pre-wrap break-words text-sm text-slate-400">{task.details}</p>}
    {task.status === 'completed' && <p className="whitespace-pre-wrap break-words text-sm text-slate-400">
      Completed {new Date(task.completed_at).toLocaleString()}{task.completion_note && ` · ${task.completion_note}`}
    </p>}
    {pending && <div className="rounded-lg border border-amber-500/30 px-3 py-2 text-sm text-amber-200">
      Pending approval · {UPDATE_ACTIONS[task.requested_action]}
      {task.update_note && <p className="mt-1 whitespace-pre-wrap break-words text-slate-300">{task.update_note}</p>}
    </div>}
    {task.update_status === 'rejected' && <p className="text-sm text-red-300">Update rejected · {task.review_note}</p>}
    {open && (action ? (
      <form onSubmit={async event => {
        event.preventDefault()
        const saved = reviewing
          ? await onReview(task.task_id, task.request_id, action, note)
          : await onUpdate(task.task_id, action, note)
        if (saved) { setAction(''); setNote('') }
      }} className="space-y-2">
        {action === 'complete' || reviewing ? <label className="block text-sm text-slate-300">
          {reviewing ? (action === 'rejected' ? 'Reason for rejection' : 'Approval notes') : 'Completion notes'}
          <textarea rows={2} required={action === 'rejected'} className="input mt-1" maxLength={2000}
            value={note} onChange={event => setNote(event.target.value)} />
        </label> : <p className="text-sm text-slate-300">Cancel this task{task.repeat_days ? ' and stop its recurrence' : ''}?</p>}
        <div className="flex gap-2">
          <button type="submit" className="btn-primary" disabled={busy}>
            {action === 'complete' ? (planner ? 'Mark completed' : 'Request completion')
              : action === 'approved' ? 'Approve update' : action === 'rejected' ? 'Reject update' : 'Confirm cancellation'}
          </button>
          <button type="button" className="btn-ghost" disabled={busy} onClick={() => setAction('')}>Back</button>
        </div>
      </form>
    ) : pending ? reviewer && <div className="flex gap-2">
      <button className="btn-primary" disabled={busy} onClick={() => { setNote(''); setAction('approved') }}>Approve</button>
      <button className="btn-ghost" disabled={busy} onClick={() => { setNote(''); setAction('rejected') }}>Reject</button>
    </div> : <div className="flex flex-wrap gap-2">
      {task.status === 'scheduled' && <button className="btn-ghost" disabled={busy}
        onClick={() => onUpdate(task.task_id, 'start', '')}>{planner ? 'Start' : 'Request start'}</button>}
      <button className="btn-primary" disabled={busy} onClick={() => { setNote(''); setAction('complete') }}>
        {planner ? 'Complete' : 'Request completion'}
      </button>
      {planner && <>
        <button className="btn-ghost" disabled={busy} onClick={() => onEdit(task)}>Edit</button>
        <button className="btn-ghost" disabled={busy} onClick={() => setAction('cancel')}>Cancel task</button>
      </>}
    </div>)}
    {task.request_id && <details className="text-sm text-slate-400" onToggle={event => {
      if (event.currentTarget.open) loadHistory()
    }}>
      <summary className="cursor-pointer">Update history</summary>
      {historyError && <p role="alert" className="text-red-300">{historyError}</p>}
      {history?.map(update => <div key={update.request_id} className="mt-2 border-l border-slate-700 pl-3">
        <p className="text-slate-300">{UPDATE_ACTIONS[update.action]} · {update.status} · {update.requester_name}</p>
        <p>{new Date(update.requested_at).toLocaleString()}{update.update_note && ` · ${update.update_note}`}</p>
        {update.reviewer_name && <p>{update.reviewer_name} · {new Date(update.reviewed_at).toLocaleString()}
          {update.review_note && ` · ${update.review_note}`}</p>}
      </div>)}
    </details>}
  </article>
}

function WorkOrders() {
  const [page, setPage] = useState(1)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  useEffect(() => {
    let active = true
    setResult(null)
    setError('')
    api.maintenanceWorkOrders(page).then(data => { if (active) setResult(data) })
      .catch(problem => { if (active) setError(problem.message) })
    return () => { active = false }
  }, [page])
  if (error) return <p role="alert" className="text-sm text-red-300">{error}</p>
  if (!result) return <p role="status" className="text-sm text-slate-400">Loading work orders…</p>
  return <div className="space-y-3">
    {result.work_orders.length === 0 && <p className="card p-5 text-sm text-slate-400">No work orders or fault logs.</p>}
    {result.work_orders.map(order => <article key={order.order_id} className="card space-y-1 p-4">
      <h3 className="font-semibold text-white">{order.machine} · {order.kind === 'fault_log' ? 'Fault log' : 'Work order'}</h3>
      <p className="text-sm text-slate-300">{order.fault}</p>
      <p className="text-xs text-slate-400">{order.department} · {order.submitted_by} · {order.priority} priority
        {' · '}{new Date(order.created_at).toLocaleString()}</p>
      <p className="text-xs text-slate-500">ID {order.order_id}</p>
    </article>)}
    {(page > 1 || result.has_more) && <div className="flex justify-end gap-2">
      <button className="btn-ghost" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous</button>
      <button className="btn-ghost" disabled={!result.has_more} onClick={() => setPage(page + 1)}>Next</button>
    </div>}
  </div>
}

export default function Maintenance() {
  const [params] = useSearchParams()
  return <MaintenanceBoard key={params.get('task') || 'all'} taskId={params.get('task')} />
}

function MaintenanceBoard({ taskId }) {
  const { refreshNotifications } = useOutletContext()
  const [section, setSection] = useState('tasks')
  const [status, setStatus] = useState(taskId ? 'all' : 'open')
  const [assignee, setAssignee] = useState('')
  const [page, setPage] = useState(1)
  const [revision, setRevision] = useState(0)
  const [schedule, setSchedule] = useState(null)
  const [assignees, setAssignees] = useState([])
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const planner = schedule?.can_schedule

  useEffect(() => {
    let active = true
    setLoading(true)
    api.maintenanceTasks(status, page, assignee, taskId).then(result => {
      if (!active) return
      if (page > 1 && !result.tasks.length) setPage(page - 1)
      else setSchedule(result)
    }).catch(problem => { if (active) setError(problem.message) })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [status, page, assignee, revision, taskId])

  useEffect(() => {
    if (!planner) return
    let active = true
    api.maintenanceAssignees().then(result => { if (active) setAssignees(result.assignees) })
      .catch(problem => { if (active) setError(problem.message) })
    return () => { active = false }
  }, [planner])

  async function mutate(operation, message) {
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const result = await operation()
      setNotice(typeof message === 'function' ? message(result) : message)
      setRevision(current => current + 1)
      refreshNotifications()
      return true
    } catch (problem) {
      setError(problem.message)
      return false
    } finally {
      setBusy(false)
    }
  }

  return <main className="mx-auto max-w-6xl space-y-5 p-5 lg:p-8">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div>
        <h1 className="text-2xl font-semibold text-white">Maintenance</h1>
        <p className="text-sm text-slate-400">{schedule?.scope === 'all' ? 'Maintenance across all departments.'
          : schedule?.scope === 'department' ? `${schedule.review_department} department maintenance.`
          : 'Your assigned shop-floor maintenance tasks.'}</p>
      </div>
      {section === 'tasks' && planner && !form && !taskId && <button className="btn-primary" onClick={() => setForm({
        kind: 'preventive', asset: '', title: '', details: '', due_date: schedule.today, assigned_to: '', repeat_days: '',
      })}><Plus size={16} /> Schedule maintenance</button>}
    </header>

    {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
    {notice && <p role="status" className="text-sm text-emerald-300">{notice}</p>}
    <div className="flex gap-2">
      <button className={section === 'tasks' ? 'btn-primary' : 'btn-ghost'} aria-pressed={section === 'tasks'}
        onClick={() => setSection('tasks')}>Scheduled tasks</button>
      <button className={section === 'orders' ? 'btn-primary' : 'btn-ghost'} aria-pressed={section === 'orders'}
        onClick={() => setSection('orders')}>Work orders and fault logs</button>
    </div>
    {section === 'orders' ? <WorkOrders /> : <>
    {form && <TaskForm key={form.task_id ?? 'new'} task={form} assignees={assignees} busy={busy}
      onClose={() => setForm(null)} onSave={async (fields, id) => {
        if (await mutate(() => api.saveMaintenanceTask(fields, id), id ? 'Task updated.' : 'Task scheduled.')) {
          setForm(null)
          setStatus('open')
          setAssignee('')
          setPage(1)
        }
      }} />}

    {taskId && section === 'tasks' && <Link to="/maintenance" className="btn-ghost">View all maintenance tasks</Link>}
    {schedule && <>
      <div className="flex flex-wrap items-center justify-between gap-3">
        {!taskId && <div aria-label="Filter maintenance tasks" className="flex flex-wrap gap-1.5">
          {Object.entries(VIEWS).map(([value, label]) => <button key={value} type="button" aria-pressed={status === value}
            onClick={() => { setStatus(value); setPage(1); setError('') }}
            className={`rounded-lg px-3 py-1.5 text-sm ${status === value ? 'bg-brand-600 text-white' : 'bg-slate-800 text-slate-300'}`}>
            {label}
          </button>)}
        </div>}
        {planner && !taskId && <label className="text-sm text-slate-300">Assignee
          <select className="input ml-2 w-auto" value={assignee} onChange={event => { setAssignee(event.target.value); setPage(1) }}>
            <option value="">All maintenance workers</option>
            {assignees.map(person => <option key={person.user_id} value={person.user_id}>{person.username}</option>)}
          </select>
        </label>}
      </div>
      {loading ? <p role="status" className="text-sm text-slate-400">Loading maintenance tasks…</p>
        : schedule.tasks.length ? <div className="grid gap-3 lg:grid-cols-2">
          {schedule.tasks.map(task => <TaskItem key={task.task_id} task={task} today={schedule.today} planner={planner} busy={busy}
            reviewer={schedule.review_department?.toLowerCase() === task.department.toLowerCase() &&
              task.requested_by !== schedule.viewer_id}
            onEdit={setForm} onUpdate={(id, action, note) => mutate(() => api.updateMaintenanceTask(id, action, note),
              result => result.update_status === 'pending' ? 'Update sent for manager approval.'
                : `Task ${action === 'start' ? 'started' : action === 'cancel' ? 'cancelled' : 'completed'}.`)}
            onReview={(id, requestId, decision, note) => mutate(
              () => api.reviewMaintenanceTask(id, requestId, decision, note), `Update ${decision}.`)} />)}
        </div> : <p className="card p-5 text-sm text-slate-400">No tasks match these filters.</p>}
      {(page > 1 || schedule.has_more) && <div className="flex items-center justify-end gap-2">
        <button className="btn-ghost" disabled={page === 1 || loading} onClick={() => setPage(page - 1)}><ChevronLeft size={16} /> Previous</button>
        <span className="text-sm text-slate-400">Page {page}</span>
        <button className="btn-ghost" disabled={!schedule.has_more || loading} onClick={() => setPage(page + 1)}>Next <ChevronRight size={16} /></button>
      </div>}
    </>}
    {!schedule && loading && <p role="status" className="text-sm text-slate-400">Loading maintenance tasks…</p>}
    </>}
  </main>
}
