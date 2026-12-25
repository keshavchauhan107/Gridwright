import { Pcm16Downsampler, TARGET_RATE, pcm16Bytes } from './pcm';

/** A microphone problem the user has to fix (no fallback engine would work either). */
export class MicError extends Error {
  override readonly name = 'MicError'; // checked by name: VoiceController does not import this lazy chunk
}

export interface Capture {
  /** The capture's own sample rate (resampled to 16 kHz before sending). */
  readonly sampleRate: number;
  stop(): void;
}

/** Input samples per frame sent to the main thread: ~43 ms at 48 kHz (frames of 20–100 ms are typical, §7.1). */
const FRAME = 2048;

/**
 * The capture worklet, loaded from a Blob URL so the build needs no asset configuration. It only mixes to mono and
 * batches samples; the resampling to 16 kHz PCM16 runs on the main thread (`pcm.ts`, one tested implementation).
 */
const WORKLET = `
class GridVoiceCapture extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(${FRAME}); this.n = 0; }
  process(inputs) {
    const input = inputs[0];
    if (input && input.length) {
      const first = input[0];
      const channels = input.length;
      for (let i = 0; i < first.length; i++) {
        let v = first[i];
        if (channels > 1) { for (let c = 1; c < channels; c++) v += input[c][i]; v /= channels; }
        this.buf[this.n++] = v;
        if (this.n === this.buf.length) {
          this.port.postMessage(this.buf, [this.buf.buffer]);
          this.buf = new Float32Array(${FRAME});
          this.n = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor('gridwright-voice-capture', GridVoiceCapture);
`;

/**
 * Microphone → 16 kHz mono PCM16LE frames (docs/voice-control.md §3). Uses an AudioWorklet, or a ScriptProcessor
 * only where AudioWorklet is missing. `onFrame` receives the bytes of each binary WebSocket frame.
 */
export async function startCapture(onFrame: (bytes: ArrayBuffer) => void): Promise<Capture> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new MicError('This browser cannot record audio here. Use Chrome or Edge, on https or localhost.');
  }
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err: any) {
    throw new MicError(micMessage(err));
  }
  const ctx = new AudioContext({ latencyHint: 'interactive' });
  let node: AudioNode | null = null;
  let url: string | null = null;
  try {
    await ctx.resume();
    const down = new Pcm16Downsampler(Math.round(ctx.sampleRate), TARGET_RATE);
    const emit = (samples: Float32Array) => {
      const pcm = down.push(samples);
      if (pcm.length) onFrame(pcm16Bytes(pcm));
    };
    const source = ctx.createMediaStreamSource(stream);
    if (ctx.audioWorklet) {
      url = URL.createObjectURL(new Blob([WORKLET], { type: 'application/javascript' }));
      await ctx.audioWorklet.addModule(url);
      const worklet = new AudioWorkletNode(ctx, 'gridwright-voice-capture', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] });
      worklet.port.onmessage = (e: MessageEvent<Float32Array>) => emit(e.data);
      node = worklet;
    } else {
      const processor = ctx.createScriptProcessor(4096, 1, 1);
      processor.onaudioprocess = (e) => {
        emit(new Float32Array(e.inputBuffer.getChannelData(0)));
        e.outputBuffer.getChannelData(0).fill(0);
      };
      node = processor;
    }
    source.connect(node);
    node.connect(ctx.destination); // pulled by the graph; its output is silence
  } catch (err: any) {
    stream.getTracks().forEach((t) => t.stop());
    void ctx.close().catch(() => undefined);
    if (url) URL.revokeObjectURL(url);
    throw new MicError(`The microphone could not be started (${err?.message ?? err}).`);
  }
  let stopped = false;
  return {
    sampleRate: ctx.sampleRate,
    stop: () => {
      if (stopped) return;
      stopped = true;
      try {
        node?.disconnect();
        if (node instanceof AudioWorkletNode) node.port.onmessage = null;
      } catch { /* already disconnected */ }
      stream.getTracks().forEach((t) => t.stop());
      void ctx.close().catch(() => undefined);
      if (url) URL.revokeObjectURL(url);
    },
  };
}

/** The same wording as browser dictation (composer/voice-input.ts). */
function micMessage(err: any): string {
  switch (err?.name) {
    case 'NotAllowedError':
    case 'SecurityError':
      return 'Microphone access is blocked. Allow it for this site in the browser (the icon in the address bar) and try again.';
    case 'NotFoundError':
    case 'OverconstrainedError':
      return 'No microphone was found. Check that one is connected and not used by another app.';
    case 'NotReadableError':
      return 'The microphone is in use by another app or could not be opened.';
    default:
      return `The microphone could not be started (${err?.message ?? err?.name ?? 'unknown error'}).`;
  }
}
