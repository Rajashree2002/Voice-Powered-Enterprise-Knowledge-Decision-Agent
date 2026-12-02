import { useEffect, useRef, useState } from 'react'
import { Mic, Square } from 'lucide-react'
import { citationHref } from '../services/citations'

function send(session, message) {
  if (session?.socket.readyState === WebSocket.OPEN) session.socket.send(JSON.stringify(message))
}

function stopPlayback(session) {
  for (const source of session.playing) source.stop()
  session.playing.clear()
  session.playAt = 0
}

function play(session, data) {
  const bytes = Uint8Array.from(atob(data), char => char.charCodeAt(0))
  const pcm = new DataView(bytes.buffer)
  const buffer = session.context.createBuffer(1, bytes.length / 2, 24000)
  const channel = buffer.getChannelData(0)
  for (let index = 0; index < channel.length; index++) channel[index] = pcm.getInt16(index * 2, true) / 32768
  const source = session.context.createBufferSource()
  source.buffer = buffer
  source.connect(session.context.destination)
  const startAt = Math.max(session.playAt, session.context.currentTime)
  source.start(startAt)
  session.playAt = startAt + buffer.duration
  session.playing.add(source)
  source.onended = () => session.playing.delete(source)
}

function percentile(values, rank) {
  const ordered = values.filter(value => value != null).sort((a, b) => a - b)
  return ordered.length ? ordered[Math.ceil(ordered.length * rank) - 1] : null
}

export default function Voice() {
  const sessionRef = useRef(null)
  const [status, setStatus] = useState('idle')
  const [mode, setMode] = useState('hands-free')
  const [knowledgeMode, setKnowledgeMode] = useState('general')
  const [talking, setTalking] = useState(false)
  const [error, setError] = useState('')
  const [transcripts, setTranscripts] = useState({ operator: '', assistant: '' })
  const [evidence, setEvidence] = useState(null)
  const [latency, setLatency] = useState({})
  const [turns, setTurns] = useState([])
  const [usage, setUsage] = useState(null)
  const [language, setLanguage] = useState('')
  const [outcome, setOutcome] = useState('')
  const [timeToOutcome, setTimeToOutcome] = useState(null)
  const [draft, setDraft] = useState(null)
  const [draftReady, setDraftReady] = useState(false)
  const [editing, setEditing] = useState(false)
  const [details, setDetails] = useState(null)
  const [submitted, setSubmitted] = useState(null)
  const [knowledgeSaved, setKnowledgeSaved] = useState(false)

  function disconnect() {
    const session = sessionRef.current
    sessionRef.current = null
    if (!session) return
    session.socket.close()
    session.stream?.getTracks().forEach(track => track.stop())
    stopPlayback(session)
    if (session.context.state !== 'closed') void session.context.close()
  }

  useEffect(() => () => disconnect(), [])

  async function start() {
    if (sessionRef.current) return
    setStatus('connecting')
    setError('')
    setDraft(null)
    setSubmitted(null)
    setKnowledgeSaved(false)
    setEvidence(null)
    setLatency({})
    setTurns([])
    setUsage(null)
    setLanguage('')
    setOutcome('')
    setTimeToOutcome(null)
    setTranscripts({ operator: '', assistant: '' })
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Microphone access requires localhost or HTTPS.')
      const context = new AudioContext({ sampleRate: 16000 })
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
      const socket = new WebSocket(`${protocol}//${location.host}/api/voice/live`)
      const session = { context, socket, playing: new Set(), playAt: 0, mode, talking: false, ready: false,
        firstAudio: null, startedAt: null }
      sessionRef.current = session
      socket.onopen = () => send(session, {
        type: 'auth', token: localStorage.getItem('ekc_token'), knowledge_mode: knowledgeMode,
      })
      socket.onerror = () => setError('The voice gateway could not be reached.')
      socket.onclose = () => {
        if (sessionRef.current !== session) return
        disconnect()
        setStatus('idle')
        setTalking(false)
        setDraft(null)
        setEditing(false)
      }
      socket.onmessage = ({ data }) => {
        const message = JSON.parse(data)
        switch (message.type) {
          case 'ready':
            session.ready = true
            session.startedAt = performance.now()
            if (session.stream) setStatus('ready')
            break
          case 'error': setError(message.message); break
          case 'audio':
            play(session, message.data)
            if (message.latency_ms != null) {
              session.firstAudio = message.latency_ms
              setLatency({ first: message.latency_ms })
            }
            break
          case 'interrupted': stopPlayback(session); session.firstAudio = null; break
          case 'transcript':
            setTranscripts(current => ({
              ...current, [message.speaker]: (current[message.speaker] + message.text).slice(-2500),
            }))
            break
          case 'evidence': setEvidence(message); break
          case 'turn_complete':
            if (message.latency_ms != null) {
              const sample = { first_audio_ms: session.firstAudio, end_to_end_ms: message.latency_ms }
              setTurns(current => [...current, sample])
              setLatency({ first: session.firstAudio, total: message.latency_ms })
            }
            session.firstAudio = null
            setTranscripts(current => ({ operator: current.operator + '\n', assistant: current.assistant + '\n' }))
            break
          case 'draft': setDraft(message.draft); setDraftReady(false); setEditing(false); break
          case 'draft_ready': setDraftReady(true); break
          case 'submitted':
            setDraft(null); setEditing(false); setSubmitted(message)
            if (message.kind === 'work_order') {
              setOutcome('work-order-raised')
              if (session.startedAt != null) setTimeToOutcome(Math.round(performance.now() - session.startedAt))
            }
            break
          case 'usage': setUsage(message.usage); break
          case 'knowledge_saved': setKnowledgeSaved(true); break
        }
      }
      await context.resume()
      await context.audioWorklet.addModule('/voice-capture.js')
      const stream = await navigator.mediaDevices.getUserMedia({ audio: {
        channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
      } })
      if (sessionRef.current !== session) {
        stream.getTracks().forEach(track => track.stop())
        return
      }
      session.stream = stream
      const microphone = context.createMediaStreamSource(stream)
      const recorder = new AudioWorkletNode(context, 'voice-capture')
      const muted = context.createGain()
      muted.gain.value = 0
      microphone.connect(recorder).connect(muted).connect(context.destination)
      recorder.port.onmessage = ({ data }) => {
        if (!session.ready || (session.mode === 'push-to-talk' && !session.talking)) return
        if (socket.bufferedAmount > 250000) return
        const pcm = new Uint8Array(data)
        send(session, { type: 'audio', data: btoa(String.fromCharCode(...pcm)) })
      }
      if (session.ready) setStatus('ready')
    } catch (problem) {
      disconnect()
      setStatus('idle')
      setError(problem.message || 'Could not start microphone capture.')
    }
  }

  function pushToTalk(active) {
    const session = sessionRef.current
    if (!session?.ready || session.talking === active) return
    session.talking = active
    setTalking(active)
    if (!active) send(session, { type: 'audio_end' })
  }

  function draftAction(type, extra = {}) {
    send(sessionRef.current, { type, draft_token: draft.draft_token, ...extra })
  }

  function recordOutcome(event) {
    setOutcome(event.target.value)
    const started = sessionRef.current?.startedAt
    if (started != null) setTimeToOutcome(Math.round(performance.now() - started))
  }

  function exportMetrics() {
    const report = {
      language, outcome, time_to_outcome_ms: timeToOutcome, turns,
      citations: evidence?.citations.map(citation => ({ source: citation.source, page: citation.page, ticket_id: citation.ticket_id })),
      recent_usage: usage,
    }
    const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
    const download = document.createElement('a')
    download.href = url
    download.download = 'plant-pilot-session.json'
    download.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  return <main className="mx-auto max-w-6xl p-5 lg:p-8 space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-4">
      <div>
        <h1 className="text-2xl font-semibold text-white">Voice Copilot</h1>
        <p className="text-sm text-slate-400">English, Hindi, Tamil, Hinglish and Tanglish</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-sm text-slate-300">Knowledge mode
          <select className="input ml-2 w-auto" disabled={status !== 'idle'} value={knowledgeMode}
            onChange={event => { setKnowledgeMode(event.target.value); setEvidence(null) }}>
            <option value="general">General chat</option>
            <option value="manufacturing">Manufacturing RAG</option>
          </select>
        </label>
        <label className="text-sm text-slate-300">Microphone mode
          <select className="input ml-2 w-auto" disabled={status !== 'idle'} value={mode} onChange={event => setMode(event.target.value)}>
            <option value="hands-free">Hands-free</option>
            <option value="push-to-talk">Push to talk</option>
          </select>
        </label>
        {status === 'idle' ? <button className="btn-primary inline-flex gap-2" onClick={start}><Mic size={16} /> Start voice</button>
          : <button className="btn-ghost inline-flex gap-2" onClick={() => {
            disconnect(); setStatus('idle'); setTalking(false); setDraft(null); setEditing(false)
          }}><Square size={16} /> End voice</button>}
      </div>
    </header>
    {error && <p role="alert" className="text-amber-300">{error}</p>}
    <div className="grid gap-5 lg:grid-cols-2">
      <section className="card space-y-4 p-5">
        <h2 className="font-medium text-white">Conversation</h2>
        <p role="status" className="text-sm text-slate-400">
          {status === 'ready' ? (mode === 'hands-free' || talking ? 'Listening. Speak anytime to interrupt.' : 'Microphone paused.')
            : status === 'connecting' ? 'Connecting and requesting microphone access…' : 'Start voice to begin.'}
        </p>
        {status === 'ready' && mode === 'push-to-talk' && <button className="btn-primary" aria-pressed={talking}
          onClick={() => pushToTalk(!talking)}>{talking ? 'Finish speaking' : 'Start speaking'}</button>}
        {Object.entries(transcripts).map(([speaker, text]) => text.trim() && <div key={speaker}>
          <h3 className="text-sm capitalize text-slate-400">{speaker}</h3>
          <p className="max-h-48 overflow-auto whitespace-pre-line text-sm text-white">{text}</p>
        </div>)}
        {(latency.first != null || latency.total != null) && <p className="text-xs text-slate-400">
          {latency.first != null && `First audio ${latency.first} ms. `}
          {latency.total != null && `Voice turn ${latency.total} ms.`}
        </p>}
      </section>
      {knowledgeMode === 'manufacturing' && <section className="card space-y-3 p-5">
        <h2 className="font-medium text-white">Evidence</h2>
        {evidence ? <>
          <p className="text-sm text-slate-300">
            {evidence.general_fallback ? 'General answer · No matching manufacturing source'
              : `Confidence ${evidence.confidence_label} · API ${evidence.latency_ms} ms`}
          </p>
          {evidence.citations.map((citation, index) => <a key={index} className="block text-sm text-indigo-300 underline"
            href={citationHref(citation)} target="_blank" rel="noopener noreferrer">
            [{index + 1}] {citation.source}{citation.page ? ` · Page ${citation.page}` : ''}
          </a>)}
          {evidence.pipeline_trace.length > 0 && <details className="text-sm text-slate-300">
            <summary>Pipeline trace</summary>
            <ol className="list-decimal pl-5">{evidence.pipeline_trace.map((step, index) => <li key={index}>{step.name || step.step}</li>)}</ol>
          </details>}
        </> : <p className="text-sm text-slate-400">Sources appear after a knowledge search.</p>}
      </section>}
    </div>
    {draft && <section className="card space-y-3 p-5">
      <h2 className="font-medium text-white">{draft.kind === 'fault_log' ? 'Fault log draft' : 'Work order draft'}</h2>
      {editing ? <form className="space-y-3" onSubmit={event => { event.preventDefault(); draftAction('edit', { details }) }}>
        <label className="block">Machine<input required maxLength={120} className="input" value={details.machine} onChange={event => setDetails({ ...details, machine: event.target.value })} /></label>
        <label className="block">Fault<textarea required maxLength={1000} className="input" value={details.fault} onChange={event => setDetails({ ...details, fault: event.target.value })} /></label>
        <label className="block">Priority<select className="input" value={details.priority} onChange={event => setDetails({ ...details, priority: event.target.value })}>
          <option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option>
        </select></label>
        <button className="btn-primary" type="submit">Save edits</button>
        <button className="btn-ghost" type="button" onClick={() => setEditing(false)}>Back</button>
      </form> : <>
        <p className="text-slate-300">{draft.machine} · {draft.priority} priority · {draft.fault}</p>
        <div className="flex gap-2">
          <button className="btn-primary" disabled={!draftReady} onClick={() => draftAction('confirm')}>Confirm</button>
          <button className="btn-ghost" onClick={() => {
            const { machine, fault, priority, kind } = draft
            setDetails({ machine, fault, priority, kind }); setEditing(true)
          }}>Edit</button>
          <button className="btn-ghost" onClick={() => draftAction('cancel')}>Cancel</button>
        </div>
      </>}
    </section>}
    {submitted && <p role="status" className="text-emerald-300">Saved mock {submitted.kind === 'fault_log' ? 'fault log' : 'work order'} {submitted.order_id}</p>}
    {knowledgeSaved && <p role="status" className="text-emerald-300">Technician’s fix is awaiting admin review.</p>}
    {turns.length > 0 && <details className="card space-y-3 p-5">
      <summary className="font-medium">Pilot metrics</summary>
      <dl className="text-sm text-slate-300">
        {[['First audio', 'first_audio_ms'], ['Voice turn', 'end_to_end_ms']].map(([label, field]) => <div key={field} className="flex gap-2">
          <dt>{label}</dt><dd>p50 {percentile(turns.map(turn => turn[field]), .5) ?? '—'} ms · p95 {percentile(turns.map(turn => turn[field]), .95) ?? '—'} ms</dd>
        </div>)}
      </dl>
      <p className="text-xs text-slate-400">Voice timing starts when the gateway receives a speech-start event or the first input transcript.</p>
      <div className="flex flex-wrap items-end gap-3">
        <label className="text-sm">Pilot language
          <select className="input" value={language} onChange={event => setLanguage(event.target.value)}>
            <option value="">Select language</option>
            {['English', 'Hindi', 'Tamil', 'Hinglish', 'Tanglish'].map(item => <option key={item}>{item}</option>)}
          </select>
        </label>
        <label className="text-sm">Outcome
          <select className="input" value={outcome} onChange={recordOutcome}>
            <option value="">Select outcome</option>
            <option value="fault-resolved">Fault resolved</option>
            <option value="work-order-raised">Work order raised</option>
            <option value="unresolved">Unresolved</option>
          </select>
        </label>
        <button className="btn-ghost" onClick={exportMetrics}>Export pilot metrics</button>
      </div>
    </details>}
  </main>
}
