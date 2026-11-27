// AudioWorklet: copies mono mic input in ~10 ms batches to the main thread.
// Resampling and framing happen on the main thread (src/voice/resampler.ts, framer.ts),
// where they are unit-tested.
class MicCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // Keep the size separately: after a transfer, this.batch is detached and its length reads 0.
    this.size = Math.max(128, Math.round(sampleRate / 100));
    this.batch = new Float32Array(this.size);
    this.fill = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.batch[this.fill++] = ch[i];
      if (this.fill === this.size) {
        this.port.postMessage(this.batch, [this.batch.buffer]);
        this.batch = new Float32Array(this.size);
        this.fill = 0;
      }
    }
    return true;
  }
}

registerProcessor("mic-capture", MicCaptureProcessor);
