import { useEffect, useState } from 'react'
import { api } from '../services/api'

export default function ModelSelector({ value, onChange, disabled }) {
  const [catalog, setCatalog] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    api.getModels().then(result => { if (active) setCatalog(result) })
      .catch(problem => { if (active) setError(problem.message) })
    return () => { active = false }
  }, [])

  const models = catalog?.models || []
  const defaultModel = models.find(model => model.id === catalog.default_model)
  const variants = models.filter(model => model.id !== catalog.default_model)
  const selectionExists = variants.some(model => `gemini|${model.id}` === value)
  useEffect(() => {
    if (!disabled && value && catalog?.gemini_configured && !selectionExists) onChange('')
  }, [catalog, value, disabled, selectionExists, onChange])

  return <div>
    <select aria-label="Choose answer model" disabled={disabled || !models.length}
      value={selectionExists ? value : ''} onChange={event => onChange(event.target.value)}
      className="input max-w-56 text-xs">
      <option value="">{defaultModel ? `${defaultModel.name} (default)` : 'Default Gemini model'}</option>
      {variants.map(model => <option key={model.id} value={`gemini|${model.id}`}>{model.name}</option>)}
    </select>
    {(error || catalog?.gemini_configured === false) && <p role="alert" className="text-xs text-amber-400">
      {error || 'Gemini needs an API key on the server.'}
    </p>}
  </div>
}
