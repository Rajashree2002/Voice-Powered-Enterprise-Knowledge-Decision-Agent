import { useEffect, useRef, useState } from 'react'
import { Mic, MicOff, Square } from 'lucide-react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../services/api'
import { citationHref } from '../services/citations'

function send(session, message) {
  if (session?.socket?.readyState === WebSocket.OPEN) session.socket.send(JSON.stringify(message))
}

function sendMicrophoneFrame(session, frame) {
  send(session, { type: 'audio', data: btoa(String.fromCharCode(...new Uint8Array(frame))) })
}

function resetMicrophoneTurn(session) {
  session.micOpen = false
  session.speechFrames = 0
  session.quietFrames = 0
  session.preroll = []
}

function streamHandsFree(session, frame) {
  const samples = new Int16Array(frame)
  const energy = samples.reduce((sum, sample) => sum + sample * sample, 0)
  const voiced = Math.sqrt(energy / samples.length) >= (session.playing.size ? 650 : 430)
  if (!session.micOpen) {
    session.preroll.push(frame)
    if (session.preroll.length > 7) session.preroll.shift()
    session.speechFrames = voiced ? session.speechFrames + 1 : 0
    if (session.speechFrames < 3) return
    session.micOpen = true
    send(session, { type: 'speech_started' })
    for (const packet of session.preroll) sendMicrophoneFrame(session, packet)
    session.preroll = []
    return
  }
  sendMicrophoneFrame(session, frame)
  session.quietFrames = voiced ? 0 : session.quietFrames + 1
  if (session.quietFrames >= 23) {
    send(session, { type: 'audio_end' })
    resetMicrophoneTurn(session)
  }
}

function stopPlayback(session) {
  const sources = [...session.playing]
  session.playing.clear()
  session.playAt = 0
  for (const source of sources) source.stop()
}

function playBuffer(session, buffer, onEnded) {
  const source = session.context.createBufferSource()
  source.buffer = buffer
  source.connect(session.context.destination)
  const startAt = Math.max(session.playAt, session.context.currentTime)
  source.start(startAt)
  session.playAt = startAt + buffer.duration
  session.playing.add(source)
  source.onended = () => {
    source.disconnect()
    if (session.playing.delete(source) && !session.playing.size) onEnded?.()
  }
}

function play(session, data, onEnded) {
  const bytes = Uint8Array.from(atob(data), char => char.charCodeAt(0))
  const pcm = new DataView(bytes.buffer)
  const buffer = session.context.createBuffer(1, bytes.length / 2, 24000)
  const channel = buffer.getChannelData(0)
  for (let index = 0; index < channel.length; index++) channel[index] = pcm.getInt16(index * 2, true) / 32768
  playBuffer(session, buffer, onEnded)
}

function percentile(values, rank) {
  const ordered = values.filter(value => value != null).sort((a, b) => a - b)
  return ordered.length ? ordered[Math.ceil(ordered.length * rank) - 1] : null
}

function ReferenceImage({ reference }) {
  const [url, setUrl] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    let objectUrl
    api.voiceReference(reference.doc_id, reference.page, controller.signal).then(blob => {
      if (controller.signal.aborted) return
      objectUrl = URL.createObjectURL(blob)
      setUrl(objectUrl)
    }).catch(() => {})
    return () => {
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [reference.doc_id, reference.page])
  if (!url) return null
  return <figure className="space-y-1">
    <a href={url} target="_blank" rel="noopener noreferrer">
      <img src={url} alt={`Reference from ${reference.source}, page ${reference.page}`}
        className="max-h-80 w-auto rounded border border-slate-700 object-contain" />
    </a>
    <figcaption className="text-xs text-slate-400">{reference.source} · Page {reference.page}</figcaption>
  </figure>
}

export default function Voice() {
  const route = useLocation()
  const navigate = useNavigate()
  const sessionRef = useRef(null)
  const [status, setStatus] = useState('idle')
  const [mode, setMode] = useState('hands-free')
  const [talking, setTalking] = useState(false)
  const [muted, setMuted] = useState(false)
  const [activity, setActivity] = useState('listening')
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
  const [recordings, setRecordings] = useState(null)

  async function refreshRecordings() {
    try {
      setRecordings((await api.voiceRecordings()).recordings)
    } catch (problem) {
      setError(problem.message)
    }
  }

  async function downloadRecording(id, kind) {
    try {
      const url = URL.createObjectURL(await api.voiceRecordingFile(id, kind))
      const link = document.createElement('a')
      link.href = url
      link.download = `${id}-${kind}.${kind === 'transcript' ? 'jsonl' : 'wav'}`
      link.click()
      setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (problem) {
      setError(problem.message)
    }
  }

  function disconnect() {
    const session = sessionRef.current
    sessionRef.current = null
    if (!session) return
    session.socket?.close()
    if (session.recorder) {
      session.recorder.port.onmessage = null
      session.recorder.disconnect()
    }
    session.stream?.getTracks().forEach(track => track.stop())
    stopPlayback(session)
    if (session.context.state !== 'closed') void session.context.close()
  }

  useEffect(() => () => disconnect(), [])

  useEffect(() => {
    if (!route.state?.startVoice) return
    // Defer the start so React's development remount never requests the mic twice.
    const timer = setTimeout(() => {
      navigate(route.pathname, { replace: true, state: null })
      void start()
    }, 0)
    return () => clearTimeout(timer)
  }, [route.key])

  function end() {
    disconnect()
    setStatus('idle')
    setTalking(false)
    setMuted(false)
    setDraft(null)
    setEditing(false)
  }

  async function start() {
    if (sessionRef.current) return
    setStatus('connecting')
    setError('')
    setActivity('listening')
    setMuted(false)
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
    let session
    try {
      if (!navigator.mediaDevices?.getUserMedia) throw new Error('Microphone access requires localhost or HTTPS.')
      const context = new AudioContext()
      session = { context, playing: new Set(), playAt: 0, mode,
        talking: false, muted: false, ready: false,
        firstAudio: null, startedAt: null }
      resetMicrophoneTurn(session)
      sessionRef.current = session
      const resumed = context.resume()
      void resumed.catch(() => {})
      const stream = await navigator.mediaDevices.getUserMedia({ audio: {
        channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
      } })
      if (sessionRef.current !== session) {
        stream.getTracks().forEach(track => track.stop())
        return
      }
      session.stream = stream
      stream.getAudioTracks().forEach(track => track.addEventListener('ended', () => {
        if (sessionRef.current !== session) return
        end()
        setError('The microphone disconnected. Reconnect it and start voice again.')
      }))
      await resumed
      await context.audioWorklet.addModule('/voice-capture.js')
      if (sessionRef.current !== session) return
      const microphone = context.createMediaStreamSource(stream)
      const recorder = new AudioWorkletNode(context, 'voice-capture')
      session.recorder = recorder
      const silentOutput = context.createGain()
      silentOutput.gain.value = 0
      microphone.connect(recorder).connect(silentOutput).connect(context.destination)

      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      const socket = new WebSocket(`${protocol}//${window.location.host}/api/voice/live`)
      session.socket = socket
      socket.onopen = () => send(session, {
        type: 'auth', token: localStorage.getItem('ekc_token'),
      })
      socket.onerror = () => {
        if (sessionRef.current === session) setError('The voice gateway could not be reached.')
      }
      socket.onclose = () => {
        if (sessionRef.current !== session) return
        end()
      }
      socket.onmessage = ({ data }) => {
        if (sessionRef.current !== session) return
        const message = JSON.parse(data)
        switch (message.type) {
          case 'ready':
            session.ready = true
            session.startedAt = performance.now()
            setStatus('ready')
            break
          case 'error': setError(message.message); break
          case 'speech_started': setActivity('hearing'); break
          case 'audio':
            play(session, message.data, () => setActivity('listening'))
            setActivity('speaking')
            if (message.latency_ms != null) {
              session.firstAudio = message.latency_ms
              setLatency({ first: message.latency_ms })
            }
            break
          case 'interrupted': stopPlayback(session); setActivity('listening'); session.firstAudio = null; break
          case 'transcript':
            setTranscripts(current => ({
              ...current, [message.speaker]: (current[message.speaker] + message.text).slice(-2500),
            }))
            break
          case 'evidence': setEvidence(message); setActivity('thinking'); break
          case 'turn_complete':
            if (message.latency_ms != null) {
              const sample = { first_audio_ms: session.firstAudio, end_to_end_ms: message.latency_ms }
              setTurns(current => [...current, sample])
              setLatency({ first: session.firstAudio, total: message.latency_ms })
            }
            session.firstAudio = null
            if (!session.playing.size) setActivity('listening')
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
      recorder.port.onmessage = ({ data }) => {
        if (!session.ready || session.muted || (session.mode === 'push-to-talk' && !session.talking)) return
        if (socket.bufferedAmount > 250000) return
        if (session.mode === 'hands-free') streamHandsFree(session, data)
        else sendMicrophoneFrame(session, data)
      }
    } catch (problem) {
      if (session && sessionRef.current !== session) return
      end()
      setError(problem.name === 'NotAllowedError'
        ? 'Allow microphone access in your browser, then start voice again.'
        : problem.message || 'Could not start microphone capture.')
    }
  }

  function pushToTalk(active) {
    const session = sessionRef.current
    if (!session?.ready || session.muted || session.talking === active) return
    session.talking = active
    setTalking(active)
    send(session, { type: active ? 'speech_started' : 'audio_end' })
  }

  function toggleMute() {
    const session = sessionRef.current
    if (!session?.ready) return
    session.muted = !session.muted
    session.stream.getAudioTracks().forEach(track => { track.enabled = !session.muted })
    if (session.muted) {
      session.talking = false
      send(session, { type: 'audio_end' })
      resetMicrophoneTurn(session)
      setTalking(false)
      if (!session.playing.size) setActivity('listening')
    }
    setMuted(session.muted)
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
        <p className="text-sm text-slate-400">Gemini Live · Manufacturing knowledge</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-sm text-slate-300">Microphone mode
          <select className="input ml-2 w-auto" disabled={status !== 'idle'} value={mode} onChange={event => setMode(event.target.value)}>
            <option value="hands-free">Hands-free</option>
            <option value="push-to-talk">Push to talk</option>
          </select>
        </label>
      </div>
    </header>
    {error && <p role="alert" className="text-amber-300">{error}</p>}
    <div className="grid gap-5 lg:grid-cols-2">
      <section className="card space-y-4 p-5">
        <h2 className="font-medium text-white">Conversation</h2>
        <p className="text-xs text-slate-400">Audio and transcripts are saved to your account.</p>
        <div className="flex flex-wrap items-center gap-4">
          {status === 'idle' && <button className="btn-primary rounded-full p-4" aria-label="Start voice"
            onClick={start}><Mic size={22} /></button>}
          {status === 'ready' && <button className={`btn-primary rounded-full p-4 ${muted ? 'bg-slate-700' : ''}`}
            aria-label={muted ? 'Unmute microphone' : 'Mute microphone'} onClick={toggleMute}>
            {muted ? <MicOff size={22} /> : <Mic size={22} />}
          </button>}
          <div>
            <p role="status" className="text-sm font-medium text-slate-200">
              {status === 'idle' ? 'Start voice'
                : status === 'connecting' ? 'Starting microphone…'
                : activity === 'thinking' ? 'Thinking…'
                : activity === 'speaking' ? 'Speaking'
                : muted ? 'Microphone muted'
                : activity === 'hearing' || talking ? 'Hearing you…'
                : mode === 'push-to-talk' ? 'Ready to record' : 'Listening…'}
            </p>
            {status === 'ready' && mode === 'hands-free' && !muted && activity === 'speaking' &&
              <p className="text-xs text-slate-400">Speak to interrupt.</p>}
          </div>
        </div>
        {status !== 'idle' && <div className="flex flex-wrap gap-2">
          {status === 'ready' && mode === 'push-to-talk' && <button className="btn-primary" aria-pressed={talking}
            disabled={muted || activity === 'thinking'}
            onClick={() => pushToTalk(!talking)}>{talking ? 'Finish speaking' : 'Start speaking'}</button>}
          <button className="btn-ghost" onClick={end}><Square size={16} /> End voice</button>
        </div>}
        {Object.entries(transcripts).map(([speaker, text]) => text.trim() && <div key={speaker}>
          <h3 className="text-sm capitalize text-slate-400">{speaker}</h3>
          <p className="max-h-48 overflow-auto whitespace-pre-line text-sm text-white">{text}</p>
        </div>)}
        {(latency.first != null || latency.total != null) && <p className="text-xs text-slate-400">
          {latency.first != null && `First audio ${latency.first} ms. `}
          {latency.total != null && `Voice turn ${latency.total} ms.`}
        </p>}
      </section>
      <section className="card space-y-3 p-5">
        <h2 className="font-medium text-white">Evidence</h2>
        {evidence ? <>
          <p className="text-sm text-slate-300">
            {evidence.scope === 'out_of_scope' ? 'Outside manufacturing scope'
              : evidence.scope === 'clarify' ? 'More manufacturing context needed'
              : evidence.general_fallback ? 'General manufacturing guidance · No matching plant source'
              : `Confidence ${evidence.confidence_label} · API ${evidence.latency_ms} ms`}
          </p>
          {evidence.citations.map((citation, index) => <a key={index} className="block text-sm text-indigo-300 underline"
            href={citationHref(citation)} target="_blank" rel="noopener noreferrer">
            [{index + 1}] {citation.source}{citation.page ? ` · Page ${citation.page}` : ''}
          </a>)}
          {evidence.images?.map(reference => <ReferenceImage key={`${reference.doc_id}:${reference.page}`}
            reference={reference} />)}
          {evidence.pipeline_trace?.length > 0 && <details className="text-sm text-slate-300">
            <summary>Pipeline trace</summary>
            <ol className="list-decimal pl-5">{evidence.pipeline_trace.map((step, index) => <li key={index}>{step.name || step.step}</li>)}</ol>
          </details>}
        </> : <p className="text-sm text-slate-400">Sources appear after a knowledge search.</p>}
      </section>
    </div>
    <details className="card p-5 space-y-3" onToggle={event => {
      if (event.currentTarget.open) void refreshRecordings()
    }}>
      <summary className="font-medium text-white">Saved voice sessions</summary>
      <button className="btn-ghost" onClick={refreshRecordings}>Refresh</button>
      {recordings?.length === 0 && <p className="text-sm text-slate-400">No saved sessions yet.</p>}
      {recordings?.map(recording => <div key={recording.id} className="flex flex-wrap items-center gap-2 border-t border-slate-700 pt-2">
        <span className="text-sm text-slate-300">{new Date(recording.saved_at).toLocaleString()}</span>
        <button className="btn-ghost" onClick={() => downloadRecording(recording.id, 'transcript')}>Transcript</button>
        <button className="btn-ghost" onClick={() => downloadRecording(recording.id, 'operator')}>Your audio</button>
        <button className="btn-ghost" onClick={() => downloadRecording(recording.id, 'assistant')}>Copilot audio</button>
      </div>)}
    </details>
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
