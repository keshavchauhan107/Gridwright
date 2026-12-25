import { describe, expect, it } from 'vitest';

import { Pcm16Downsampler, downsampleToPcm16, pcm16Bytes, toPcm16 } from './pcm';

const sine = (n: number, rate: number, hz = 440, amp = 0.5) =>
  Float32Array.from({ length: n }, (_, i) => amp * Math.sin((2 * Math.PI * hz * i) / rate));

describe('PCM16 downsampling (docs/voice-control.md §7.1)', () => {
  it('converts floats to clipped signed 16-bit samples', () => {
    expect(toPcm16(0)).toBe(0);
    expect(toPcm16(1)).toBe(32767);
    expect(toPcm16(-1)).toBe(-32768);
    expect(toPcm16(2)).toBe(32767);
    expect(toPcm16(-3)).toBe(-32768);
    expect(toPcm16(0.5)).toBe(16384);
    expect(toPcm16(Number.NaN)).toBe(0);
  });

  it('48 kHz → 16 kHz averages each group of three samples', () => {
    const out = downsampleToPcm16(Float32Array.from([0.3, 0.3, 0.3, -0.6, 0, 0, 1, 1, 1]), 48000);
    expect(Array.from(out)).toEqual([toPcm16(0.3), toPcm16(-0.2), 32767]);
  });

  it('keeps the rate when it is already 16 kHz', () => {
    const input = Float32Array.from([0, 0.25, -0.25, 1]);
    expect(Array.from(downsampleToPcm16(input, 16000))).toEqual([0, toPcm16(0.25), toPcm16(-0.25), 32767]);
  });

  it('gives one second of output per second of input at 44.1 and 48 kHz', () => {
    expect(downsampleToPcm16(sine(44100, 44100), 44100).length).toBe(16000);
    expect(downsampleToPcm16(sine(48000, 48000), 48000).length).toBe(16000);
  });

  it('gives the same samples whether the audio arrives at once or in chunks', () => {
    for (const rate of [48000, 44100, 22050]) {
      const audio = sine(rate / 2, rate, 300);
      const whole = downsampleToPcm16(audio, rate);
      const stream = new Pcm16Downsampler(rate);
      const parts: number[] = [];
      for (let i = 0; i < audio.length; ) {
        const size = 1 + ((i * 7919) % 2048); // uneven frames, as a capture delivers them
        parts.push(...stream.push(audio.subarray(i, i + size)));
        i += size;
      }
      expect(parts).toEqual(Array.from(whole));
    }
  });

  it('keeps a 300 Hz tone (speech band) and its level', () => {
    const out = downsampleToPcm16(sine(48000, 48000, 300, 0.5), 48000);
    const peak = Math.max(...Array.from(out, Math.abs));
    expect(peak).toBeGreaterThan(0.95 * 0.5 * 32767);
    expect(peak).toBeLessThanOrEqual(0.5 * 32767 + 1);
  });

  it('rejects upsampling and invalid rates', () => {
    expect(() => new Pcm16Downsampler(8000)).toThrow();
    expect(() => new Pcm16Downsampler(0)).toThrow();
    expect(() => new Pcm16Downsampler(44100.5)).toThrow();
  });

  it('writes little-endian bytes', () => {
    const bytes = new Uint8Array(pcm16Bytes(Int16Array.from([1, -2, 0x1234])));
    expect(Array.from(bytes)).toEqual([0x01, 0x00, 0xfe, 0xff, 0x34, 0x12]);
  });
});
