/** The speech service's input: mono PCM16 little-endian at 16 kHz (docs/voice-control.md §7.1). */
export const TARGET_RATE = 16000;

/**
 * Float32 audio at the capture rate (usually 48 or 44.1 kHz) → 16 kHz PCM16. Each output sample is the mean of the
 * input samples it covers, a box filter that is cheap anti-aliasing for speech. Output sample `k` covers input
 * samples `[floor(k·in/out), floor((k+1)·in/out))`; those bounds are absolute, so feeding the audio in chunks gives
 * exactly the same samples as feeding it at once (the incomplete tail waits for the next chunk).
 */
export class Pcm16Downsampler {
  /** Absolute index of the first sample in `pending`. */
  private base = 0;
  /** Absolute index of the next output sample. */
  private next = 0;
  private pending = new Float32Array(0);

  constructor(
    readonly inRate: number,
    readonly outRate: number = TARGET_RATE,
  ) {
    if (!(inRate > 0 && outRate > 0) || !Number.isInteger(inRate) || !Number.isInteger(outRate)) {
      throw new Error(`Invalid sample rates ${inRate} → ${outRate}`);
    }
    if (outRate > inRate) throw new Error(`Cannot upsample ${inRate} → ${outRate}`);
  }

  /** Add captured samples; returns the 16-bit samples that are complete. */
  push(input: Float32Array): Int16Array {
    const buf = this.pending.length ? concat(this.pending, input) : input;
    const end = this.base + buf.length;
    const out: number[] = [];
    for (;;) {
      const from = this.bound(this.next);
      const to = this.bound(this.next + 1);
      if (to > end) break;
      let sum = 0;
      for (let i = from; i < to; i++) sum += buf[i - this.base];
      out.push(toPcm16(sum / (to - from)));
      this.next++;
    }
    const keep = this.bound(this.next);
    this.pending = buf.slice(keep - this.base);
    this.base = keep;
    return Int16Array.from(out);
  }

  /** First input sample of output sample `k` (exact: integers below 2^53). */
  private bound(k: number): number {
    return Math.floor((k * this.inRate) / this.outRate);
  }
}

/** Downsample a whole buffer at once (see `Pcm16Downsampler`). */
export function downsampleToPcm16(input: Float32Array, inRate: number, outRate: number = TARGET_RATE): Int16Array {
  return new Pcm16Downsampler(inRate, outRate).push(input);
}

/** A float sample in [-1, 1] → a signed 16-bit sample (clipped). */
export function toPcm16(v: number): number {
  const s = Number.isFinite(v) ? Math.max(-1, Math.min(1, v)) : 0;
  return s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff);
}

/** The bytes of a binary frame: little-endian whatever the platform's byte order. */
export function pcm16Bytes(samples: Int16Array): ArrayBuffer {
  const out = new ArrayBuffer(samples.length * 2);
  const view = new DataView(out);
  for (let i = 0; i < samples.length; i++) view.setInt16(i * 2, samples[i], true);
  return out;
}

function concat(a: Float32Array, b: Float32Array): Float32Array {
  const out = new Float32Array(a.length + b.length);
  out.set(a);
  out.set(b, a.length);
  return out;
}
