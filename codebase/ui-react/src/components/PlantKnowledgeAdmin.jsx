import { useEffect, useState } from 'react'
import { api } from '../services/api'

export default function PlantKnowledgeAdmin() {
  const [drafts, setDrafts] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    api.plantKnowledgeDrafts().then(setDrafts).catch(problem => setError(problem.message))
  }, [])

  async function act(draft, status) {
    setBusy(true)
    setError('')
    try {
      if (status === 'export') {
        const url = URL.createObjectURL(await api.exportPlantKnowledgeDraft(draft.draft_id))
        const download = document.createElement('a')
        download.href = url
        download.download = `plant-fix-${draft.draft_id}.docx`
        download.click()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      } else {
        await api.reviewPlantKnowledgeDraft(draft.draft_id, status)
        setDrafts(current => current.map(row => row.draft_id === draft.draft_id ? { ...row, status } : row))
      }
    } catch (problem) {
      setError(problem.message)
    } finally {
      setBusy(false)
    }
  }

  return <section className="card space-y-4 p-5">
    <h2 className="font-medium">Technician knowledge drafts</h2>
    <p className="text-sm text-slate-400">Review each draft. Export approved drafts and upload them to the Plant repository.</p>
    {error && <p role="alert" className="text-amber-300">{error}</p>}
    {drafts?.length === 0 && <p className="text-sm text-slate-400">No drafts to review.</p>}
    {drafts?.map(draft => <article key={draft.draft_id} className="space-y-2 rounded-lg border border-slate-700 p-4">
      <h3>{draft.machine} <span className="text-xs capitalize text-slate-400">{draft.status}</span></h3>
      <p className="text-sm">{draft.symptom}</p>
      <p className="whitespace-pre-wrap text-sm text-slate-300">{draft.steps}</p>
      {draft.status === 'pending' && <div className="flex gap-2">
        <button className="btn-primary" disabled={busy} onClick={() => act(draft, 'approved')}>Approve</button>
        <button className="btn-ghost" disabled={busy} onClick={() => act(draft, 'rejected')}>Reject</button>
      </div>}
      {draft.status === 'approved' && <button className="btn-ghost" disabled={busy} onClick={() => act(draft, 'export')}>Export for ingestion</button>}
    </article>)}
  </section>
}
