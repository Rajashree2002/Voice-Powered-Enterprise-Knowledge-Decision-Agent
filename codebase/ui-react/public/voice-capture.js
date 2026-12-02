class VoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super()
    this.frame = new Int16Array(640)
    this.index = 0
    this.resamplePhase = 0
    this.sampleSum = 0
    this.sampleCount = 0
  }

  process(inputs) {
    const samples = inputs[0]?.[0]
    if (!samples) return true
    for (const sample of samples) {
      // Process microphone audio at the browser's native rate and send 16 kHz PCM.
      this.sampleSum += sample
      this.sampleCount++
      this.resamplePhase += 16000
      if (this.resamplePhase < sampleRate) continue
      this.resamplePhase -= sampleRate
      const limited = Math.max(-1, Math.min(1, this.sampleSum / this.sampleCount))
      this.sampleSum = 0
      this.sampleCount = 0
      this.frame[this.index++] = limited * (limited < 0 ? 32768 : 32767)
      if (this.index === this.frame.length) {
        this.port.postMessage(this.frame.buffer, [this.frame.buffer])
        this.frame = new Int16Array(640)
        this.index = 0
      }
    }
    return true
  }
}

registerProcessor('voice-capture', VoiceCapture)
