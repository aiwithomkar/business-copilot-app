import { encodePcmWav, resampleMono } from './audio';

export type VoiceRecording = { inputLabel: string; stop: () => Promise<Blob>; cancel: () => void };
type Options = {
  deviceId: string;
  signal: AbortSignal;
  onLevel: (rms: number, seconds: number) => void;
  onLimit: () => void;
  onDisconnected: () => void;
};

/** Called only from an explicit microphone button gesture. No background capture. */
export async function recordVoice(options: Options): Promise<VoiceRecording> {
  if (options.signal.aborted) throw new DOMException('Recording cancelled.', 'AbortError');
  if (!navigator.mediaDevices?.getUserMedia || !window.AudioContext) {
    throw new Error('Microphone recording needs a supported browser on localhost or HTTPS. Try Chrome.');
  }
  // Unlock the audio context while the button's user activation is still active.
  const context = new AudioContext({ latencyHint: 'interactive' });
  const resumed = context.resume();
  // Permission can remain pending after resume rejects. Attach a handler now;
  // awaiting the original promise below still reports that failure to the UI.
  void resumed.catch(() => undefined);
  let stream: MediaStream | undefined;
  let source: MediaStreamAudioSourceNode | undefined;
  let node: AudioWorkletNode | undefined;
  let mute: GainNode | undefined;
  let closed = false;
  let stopping = false;
  const parts: Float32Array[] = [];
  let frameCount = 0;
  let stopped: (() => void) | undefined;
  const disconnected = () => { if (!closed && !stopping) options.onDisconnected(); };
  const cleanup = () => {
    if (closed) return;
    closed = true;
    options.signal.removeEventListener('abort', cleanup);
    for (const track of stream?.getTracks() || []) { track.removeEventListener('ended', disconnected); track.stop(); }
    source?.disconnect(); node?.disconnect(); mute?.disconnect();
    if (node) node.port.onmessage = null;
    stopped?.();
    void context.close().catch(() => undefined);
  };
  options.signal.addEventListener('abort', cleanup, { once: true });
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: {
      ...(options.deviceId ? { deviceId: { exact: options.deviceId } } : {}),
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
    }, video: false });
    if (options.signal.aborted || closed) {
      stream.getTracks().forEach(track => track.stop());
      throw new DOMException('Recording cancelled.', 'AbortError');
    }
    await resumed;
    await context.audioWorklet.addModule('/voice-capture.js');
    if (options.signal.aborted || closed) throw new DOMException('Recording cancelled.', 'AbortError');
    source = context.createMediaStreamSource(stream);
    node = new AudioWorkletNode(context, 'kana-voice-capture', { outputChannelCount: [1] });
    mute = context.createGain();
    mute.gain.value = 0;
    node.port.onmessage = ({ data }) => {
      if (closed) return;
      if (data.type === 'samples' && data.samples instanceof Float32Array) {
        const available = Math.max(0, Math.ceil(context.sampleRate * 30) - frameCount);
        const samples = data.samples.slice(0, available);
        if (samples.length) { parts.push(samples); frameCount += samples.length; }
        if (!stopping) options.onLevel(data.rms, data.seconds);
      } else if (data.type === 'limit') options.onLimit();
      else if (data.type === 'stopped') stopped?.();
    };
    source.connect(node); node.connect(mute); mute.connect(context.destination);
    stream.getAudioTracks().forEach(track => track.addEventListener('ended', disconnected));
    return {
      inputLabel: stream.getAudioTracks()[0]?.label || 'System microphone',
      cancel: () => { cleanup(); parts.length = 0; },
      stop: async () => {
        if (closed || stopping) throw new DOMException('Recording cancelled.', 'AbortError');
        stopping = true;
        let timer: ReturnType<typeof setTimeout> | undefined;
        let samples: Float32Array;
        try {
          await new Promise<void>(resolve => {
            stopped = resolve;
            timer = setTimeout(resolve, 250);
            node?.port.postMessage('stop');
          });
          if (options.signal.aborted || closed) throw new DOMException('Recording cancelled.', 'AbortError');
          samples = new Float32Array(frameCount);
          let offset = 0;
          for (const part of parts) { samples.set(part, offset); offset += part.length; }
        } finally {
          clearTimeout(timer);
          cleanup(); parts.length = 0;
        }
        if (samples.length < context.sampleRate * 0.3) throw new Error('I didn’t catch that. Tap the microphone and speak for a moment.');
        const pcm = resampleMono(samples, context.sampleRate, 16000);
        let peak = 0;
        for (const sample of pcm) peak = Math.max(peak, Math.abs(sample));
        if (peak < 0.002) throw new Error('No sound was detected. Check your microphone in Audio settings.');
        return new Blob([encodePcmWav(pcm, 16000)], { type: 'audio/wav' });
      },
    };
  } catch (error) {
    cleanup();
    throw error;
  }
}
