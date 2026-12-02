class VoiceCapture extends AudioWorkletProcessor {
  constructor() {
    super()
    this.frame = new Int16Array(640)
    this.index = 0
  }

  process(inputs) {
    const samples = inputs[0]?.[0]
    if (!samples) return true
    for (const sample of samples) {
      const limited = Math.max(-1, Math.min(1, sample))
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
