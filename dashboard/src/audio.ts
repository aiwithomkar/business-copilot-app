/** Audio conversion only. Microphone permission and recording belong to the UI. */
const OUTPUT_RATE = 16_000;

function validateRate(rate: number) {
  if (!Number.isInteger(rate) || rate < 8_000 || rate > 192_000) {
    throw new RangeError('Use an audio sample rate between 8,000 and 192,000 Hz.');
  }
}

function validateSamples(samples: Float32Array) {
  if (!(samples instanceof Float32Array) || samples.some(value => !Number.isFinite(value))) {
    throw new TypeError('Audio samples must be finite Float32 values.');
  }
}

/** Encode mono PCM16 WAV with a standard 44-byte, little-endian RIFF header. */
export function encodePcmWav(samples: Float32Array, sampleRate = OUTPUT_RATE): ArrayBuffer {
  validateRate(sampleRate);
  validateSamples(samples);
  if (!samples.length || samples.length > (0xffffffff - 36) / 2) {
    throw new RangeError('The audio recording is empty or too large.');
  }
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const label = (offset: number, value: string) => {
    for (let index = 0; index < value.length; index++) view.setUint8(offset + index, value.charCodeAt(index));
  };
  label(0, 'RIFF');
  view.setUint32(4, buffer.byteLength - 8, true);
  label(8, 'WAVE'); label(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  label(36, 'data');
  view.setUint32(40, samples.length * 2, true);
  samples.forEach((sample, index) => {
    const value = Math.max(-1, Math.min(1, sample));
    view.setInt16(44 + index * 2, Math.round(value * (value < 0 ? 32768 : 32767)), true);
  });
  return buffer;
}

function gcd(left: number, right: number): number {
  while (right) [left, right] = [right, left % right];
  return left;
}

/**
 * Resample mono audio using a windowed-sinc low-pass filter. Decimation without
 * this filter aliases high frequencies into the speech band. Cached fractional
 * phases keep normal 44.1/48 kHz microphone recordings inexpensive to convert.
 */
export function resampleMono(samples: Float32Array, sourceRate: number, targetRate = OUTPUT_RATE): Float32Array {
  validateRate(sourceRate);
  validateRate(targetRate);
  validateSamples(samples);
  if (sourceRate === targetRate || !samples.length) return samples.slice();
  const output = new Float32Array(Math.round(samples.length * targetRate / sourceRate));
  const cutoff = Math.min(1, targetRate / sourceRate) * 0.94;
  const radius = Math.ceil(16 / cutoff);
  const phaseCount = Math.min(1024, targetRate / gcd(sourceRate, targetRate));
  const filters = new Map<number, Float64Array>();
  for (let index = 0; index < output.length; index++) {
    const position = index * sourceRate / targetRate;
    let center = Math.floor(position);
    let phase = Math.round((position - center) * phaseCount);
    if (phase === phaseCount) { center++; phase = 0; }
    let filter = filters.get(phase);
    if (!filter) {
      filter = new Float64Array(radius * 2 + 1);
      let sum = 0;
      for (let tap = -radius; tap <= radius; tap++) {
        const distance = tap - phase / phaseCount;
        const argument = Math.PI * cutoff * distance;
        const sinc = Math.abs(argument) < 1e-12 ? 1 : Math.sin(argument) / argument;
        const window = 0.5 + 0.5 * Math.cos(Math.PI * distance / (radius + 1));
        const weight = cutoff * sinc * window;
        filter[tap + radius] = weight;
        sum += weight;
      }
      for (let tap = 0; tap < filter.length; tap++) filter[tap] /= sum;
      filters.set(phase, filter);
    }
    let value = 0;
    for (let tap = -radius; tap <= radius; tap++) {
      const sampleIndex = Math.max(0, Math.min(samples.length - 1, center + tap));
      value += samples[sampleIndex] * filter[tap + radius];
    }
    output[index] = value;
  }
  return output;
}
