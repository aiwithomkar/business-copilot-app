import { useEffect, useId, useRef, useState, type CSSProperties } from 'react';
import { Check, ChevronDown, LoaderCircle, Mic, Play, RefreshCw, Settings2, Square, Volume2, X } from 'lucide-react';
import type { AssistantSnapshot } from '../assistantSnapshot';
import { recordVoice, type VoiceRecording } from '../voiceRecorder';
import type { VoiceHandoff } from '../directCalling';
import { CampaignRequestError, campaignRequest, campaignUnresolved, readCampaignReference, rememberCampaignReference, type CampaignReference, type VoiceCampaignResult } from '../telegramCampaign';
import './speech.css';

type Language = 'en' | 'hi' | 'kn';
type Stage = 'idle' | 'permission' | 'listening' | 'transcribing' | 'thinking' | 'synthesizing' | 'speaking' | 'ready';
type Preferences = { language: Language; input: string; output: string };
type Operation = { id: number; controller: AbortController };
type OutputAudio = HTMLAudioElement & { setSinkId?: (deviceId: string) => Promise<void> };
type OutputDevices = MediaDevices & { selectAudioOutput?: () => Promise<MediaDeviceInfo> };
const PREFS = 'kana-voice-v1';
function loadPreferences(): Preferences {
  try {
    const p = JSON.parse(localStorage.getItem(PREFS) || '{}');
    return { language: ['hi', 'en', 'kn'].includes(p.language) ? p.language : 'hi', input: typeof p.input === 'string' ? p.input : '', output: typeof p.output === 'string' ? p.output : '' };
  } catch { return { language: 'hi', input: '', output: '' }; }
}
const labels: Record<Stage, string> = {
  idle: 'Your store, just ask.', permission: 'Allow your microphone', listening: 'Listening…',
  transcribing: 'Hearing your question…', thinking: 'Understanding your request…',
  synthesizing: 'Preparing your reply…', speaking: 'Here’s your update.', ready: 'Your update is ready.',
};
function microphoneError(error: unknown): string {
  const name = error instanceof Error ? error.name : '';
  if (name === 'NotAllowedError' || name === 'SecurityError') return 'Microphone access is blocked. Allow it in your browser’s site settings, then try again.';
  if (name === 'NotFoundError' || name === 'OverconstrainedError') return 'That microphone is unavailable. Reconnect it or choose another in Audio settings.';
  if (name === 'NotReadableError') return 'Your microphone is busy. Close any app using it and try again.';
  return error instanceof Error ? error.message : 'Could not hear your question. Please try again.';
}
async function checkedJson(response: Response) {
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof body?.detail === 'string' ? body.detail : 'The voice service is unavailable. Please try again.');
  if (!body || typeof body !== 'object') throw new Error('The voice service returned an unexpected response. Restart the local dashboard and try again.');
  return body;
}

type Props = { getSnapshot: () => AssistantSnapshot; merchantReady: boolean; profileLoading: boolean; onSaveMerchant: (name:string,store:string)=>Promise<boolean>; onSupplierCall:(handoff:VoiceHandoff)=>void };
export default function SpeechControl({ getSnapshot, merchantReady, profileLoading, onSaveMerchant, onSupplierCall }: Props) {
  const [open, setOpen] = useState(false);
  const [stage, setStage] = useState<Stage>('idle');
  const [preferences, setPreferences] = useState(loadPreferences);
  const [devices, setDevices] = useState<MediaDeviceInfo[]>([]);
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [checking, setChecking] = useState(true);
  const [connectionError, setConnectionError] = useState('');
  const [error, setError] = useState('');
  const [deviceNote, setDeviceNote] = useState('');
  const [inputLabel, setInputLabel] = useState('System microphone');
  const [transcript, setTranscript] = useState('');
  const [answer, setAnswer] = useState('');
  const [answerLanguage, setAnswerLanguage] = useState<Language>('hi');
  const [audioUrl, setAudioUrl] = useState('');
  const [playbackNote, setPlaybackNote] = useState('');
  const [seconds, setSeconds] = useState(0);
  const [level, setLevel] = useState(0);
  const [typed, setTyped] = useState('');
  const [profileOpen,setProfileOpen] = useState(false);
  const [merchantName,setMerchantName] = useState('');
  const [merchantStore,setMerchantStore] = useState('');
  const [sourceDate,setSourceDate] = useState('');
  const [savedCampaign, setSavedCampaign] = useState(readCampaignReference);
  const [campaign, setCampaign] = useState<VoiceCampaignResult | null>(null);
  const campaignReference = useRef<CampaignReference | null>(savedCampaign);
  const sendingCampaign = useRef(false);
  const titleId = useId();
  const panel = useRef<HTMLDivElement>(null);
  const audio = useRef<OutputAudio>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const recorder = useRef<VoiceRecording | null>(null);
  const operation = useRef<Operation | null>(null);
  const sequence = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const currentUrl = useRef('');
  const alive = useRef(true);
  const propsRef = useRef({ getSnapshot, preferences, merchantReady, onSaveMerchant, onSupplierCall });
  propsRef.current = { getSnapshot, preferences, merchantReady, onSaveMerchant, onSupplierCall };
  const finishRef = useRef<() => void>(() => undefined);
  const startRef = useRef<() => void>(()=>undefined);
  const greeted = useRef(false), autoListenNext = useRef(false), openRef=useRef(false);
  openRef.current=open;
  const closeRef = useRef<() => void>(() => undefined);
  const busy = ['permission', 'listening', 'transcribing', 'thinking', 'synthesizing'].includes(stage);
  const working = ['transcribing', 'thinking', 'synthesizing'].includes(stage);
  const active = (op: Operation) => alive.current && operation.current === op && !op.controller.signal.aborted;

  function clearTimer() { if (timer.current) clearTimeout(timer.current); timer.current = null; }
  function cancelActive() {
    autoListenNext.current=false;
    clearTimer(); operation.current?.controller.abort(); operation.current = null;
    recorder.current?.cancel(); recorder.current = null;
    audio.current?.pause();
  }
  function clearAudio() {
    const previousUrl = currentUrl.current;
    currentUrl.current = '';
    const element = audio.current;
    if (element) { element.pause(); element.removeAttribute('src'); element.load(); }
    if (previousUrl) URL.revokeObjectURL(previousUrl);
    setAudioUrl(''); setPlaybackNote('');
  }
  function close() { cancelActive(); clearAudio(); setOpen(false); setStage('idle'); setError(''); setTranscript(''); setAnswer(''); }
  closeRef.current = close;
  function begin() {
    cancelActive(); clearAudio(); setError(''); setTranscript(''); setAnswer(''); setSeconds(0); setLevel(0);
    const op = { id: ++sequence.current, controller: new AbortController() };
    operation.current = op;
    return op;
  }
  function boundRequest(op: Operation) {
    clearTimer();
    timer.current = setTimeout(() => {
      if (!active(op)) return;
      op.controller.abort(); operation.current = null;
      setStage('ready'); setError('This is taking longer than expected. Please try again.');
    }, 180_000);
  }
  async function refreshDevices() {
    if (!navigator.mediaDevices?.enumerateDevices) return;
    try { const list = await navigator.mediaDevices.enumerateDevices(); if (alive.current) setDevices(list); } catch { /* Default system audio remains available. */ }
  }
  async function checkConnection(signal?: AbortSignal) {
    setChecking(true); setConnectionError('');
    try {
      const body = await checkedJson(await fetch('/api/speech/status', { signal, cache: 'no-store' }));
      if (typeof body.configured !== 'boolean') throw new Error('Restart the local dashboard to enable voice questions.');
      if (signal?.aborted || !alive.current) return;
      setConfigured(body.configured);
      if (!body.configured) setConnectionError('Voice is not connected yet. Check the local OpenAI setup and restart the backend.');
    } catch (e) {
      if (signal?.aborted || !alive.current) return;
      setConfigured(false); setConnectionError(e instanceof Error ? e.message : 'Cannot reach the local voice service.');
    } finally { if (!signal?.aborted && alive.current) setChecking(false); }
  }
  useEffect(() => {
    alive.current = true;
    const controller = new AbortController();
    void checkConnection(controller.signal); void refreshDevices();
    const media = navigator.mediaDevices;
    const onChange = () => { void refreshDevices(); };
    media?.addEventListener?.('devicechange', onChange);
    return () => {
      alive.current = false; controller.abort(); cancelActive();
      if (currentUrl.current) URL.revokeObjectURL(currentUrl.current);
      media?.removeEventListener?.('devicechange', onChange);
    };
  }, []);
  useEffect(() => { try { localStorage.setItem(PREFS, JSON.stringify(preferences)); } catch { /* Preferences can stay in memory. */ } }, [preferences]);
  useEffect(() => {
    if (!open) return;
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    panel.current?.querySelector<HTMLButtonElement>('[aria-label="Close voice assistant"]')?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); closeRef.current(); return; }
      if (event.key !== 'Tab') return;
      const fields = Array.from(panel.current?.querySelectorAll<HTMLElement>('button:not([disabled]),input:not([disabled]),select:not([disabled]),summary,a[href]') || []).filter(el => el.offsetParent !== null);
      const first = fields[0], last = fields[fields.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus(); }
    };
    document.addEventListener('keydown', onKey);
    return () => { document.body.style.overflow = previousOverflow; document.removeEventListener('keydown', onKey); trigger.current?.focus(); };
  }, [open]);

  async function playReply(url = currentUrl.current) {
    const element = audio.current;
    if (!element || !url) return;
    setPlaybackNote('');
    try {
      const sink = propsRef.current.preferences.output;
      if (sink && !element.setSinkId) throw new Error('Choose your Bluetooth speaker as the laptop’s sound output, then use System speaker here.');
      if (element.setSinkId) await element.setSinkId(sink);
      if (!alive.current || currentUrl.current !== url) return;
      element.src = url;
      await element.play();
    } catch (e) {
      if (!alive.current || currentUrl.current !== url) return;
      setStage('ready');
      const name = e instanceof Error ? e.name : '';
      setPlaybackNote(name === 'NotAllowedError' ? 'Your reply is ready. Press Play reply to hear it. If playback is still blocked, choose System speaker in Audio settings.' : 'Your reply is ready. Check the selected speaker in Audio settings, then press Play reply.');
    }
  }
  async function speak(text: string, language: Language, op: Operation) {
    setStage('synthesizing');
    const response = await fetch('/api/speech', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, language }), signal: op.controller.signal });
    if (!response.ok) { await checkedJson(response); return; }
    if (!response.headers.get('Content-Type')?.includes('audio/wav')) throw new Error('No playable reply was returned. Please try the voice again.');
    const bytes = await response.blob();
    if (bytes.size < 44 || bytes.size > 9_000_000) throw new Error('The spoken reply could not be played. Please try again.');
    if (!active(op)) return;
    clearAudio();
    const url = URL.createObjectURL(bytes);
    currentUrl.current = url; setAudioUrl(url); setStage('ready');
    await playReply(url);
  }
  async function askAndSpeak(text: string, language: Language, op: Operation, mode:'ask'|'welcome'='ask', snapshotOverride?:AssistantSnapshot) {
    setStage('thinking');
    const snapshot = snapshotOverride||propsRef.current.getSnapshot();
    const response = await checkedJson(await fetch('/api/dashboard/ask', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...(mode==='ask'?{text}:{}), language, snapshot, mode, include_greeting:mode==='welcome'||!greeted.current }), signal: op.controller.signal,
    }));
    if (!active(op)) return;
    if(response.route==='supplier_call'){
      if(response.handoff?.kind!=='supplier_call'||response.handoff.original_transcript!==text||response.original_transcript!==text||response.handoff.language!==language)throw new Error('The supplier request could not be passed on exactly. Please try again.');
      close();
      propsRef.current.onSupplierCall({id:crypto.randomUUID(),original_transcript:text,language});
      return;
    }
    if(response.route==='telegram_campaign'){
      if(mode!=='ask'||response.handoff?.kind!=='telegram_campaign'||response.handoff.original_transcript!==text||response.original_transcript!==text||response.handoff.language!==language)throw new Error('The campaign request could not be passed on exactly. Please try again.');
      await launchCampaign(text, language, op);
      return;
    }
    if (typeof response.text !== 'string' || !response.text.trim() || response.text.length > 2000 || !['en', 'hi', 'kn'].includes(response.language)) throw new Error('The store update could not be read. Please ask again.');
    setAnswer(response.text); setAnswerLanguage(response.language);
    setSourceDate(response.snapshot_date||snapshot.report_date);greeted.current=true;
    autoListenNext.current=mode==='welcome';
    await speak(response.text, response.language, op);
  }
  async function welcome(override?:AssistantSnapshot){
    const op=begin();boundRequest(op);setProfileOpen(false);
    try{await askAndSpeak('',propsRef.current.preferences.language,op,'welcome',override);}catch(e){fail(op,e);}finally{done(op);}
  }
  function openAssistant(){
    setOpen(true);
    if(checking||profileLoading)return;
    if(campaignReference.current && !campaignReference.current.not_dispatched && (!campaign || campaignUnresolved(campaignReference.current))){void refreshCampaign();return;}
    const snapshot=propsRef.current.getSnapshot();
    if(!propsRef.current.merchantReady||!snapshot.owner_name.trim()){setMerchantName(snapshot.owner_name);setMerchantStore(snapshot.store_name);setProfileOpen(true);return;}
    if(configured===false)return;
    if(!greeted.current)void welcome();else void startCapture();
  }
  function applyCampaign(result: VoiceCampaignResult, reference: CampaignReference) {
    if (campaignReference.current?.key !== reference.key) return;
    const updated = { ...reference, status: result.status };
    // The key was saved before dispatch. A later storage failure must not hide delivery.
    try { rememberCampaignReference(updated); } catch { /* Recover the original key next time. */ }
    campaignReference.current = updated;
    if (alive.current) { setSavedCampaign(updated); setCampaign(result); }
  }
  async function launchCampaign(text: string, language: Language, op: Operation) {
    if (sendingCampaign.current || campaignUnresolved(campaignReference.current)) throw new Error('A previous campaign still needs a delivery check. Use Check delivery before asking for another send.');
    const reference: CampaignReference = { key: crypto.randomUUID(), status: 'unresolved', original_transcript: text, language };
    // Persist BEFORE the network write. A lost response must recover with GET, never resend.
    rememberCampaignReference(reference);
    campaignReference.current = reference; setSavedCampaign(reference); setCampaign(null);
    sendingCampaign.current = true; autoListenNext.current = false;
    try {
      const result = await campaignRequest(reference.key, { transcript: text, language, signal: op.controller.signal });
      applyCampaign(result, reference);
      if (!active(op)) return;
      setAnswer(result.text); setAnswerLanguage(result.language); greeted.current = true;
      await speak(result.text, result.language, op);
    } catch (error) {
      if (error instanceof CampaignRequestError && error.notDispatched && campaignReference.current?.key === reference.key) {
        const rejected: CampaignReference = { ...reference, status: 'needs_details', not_dispatched: true };
        rememberCampaignReference(rejected);
        campaignReference.current = rejected;
        if (alive.current) setSavedCampaign(rejected);
      }
      throw error;
    } finally { sendingCampaign.current = false; }
  }
  async function refreshCampaign() {
    const reference = campaignReference.current;
    if (!reference || sendingCampaign.current || busy) return;
    const op = begin(); boundRequest(op); setStage('thinking'); setTranscript(reference.original_transcript);
    try {
      const result = await campaignRequest(reference.key, { signal: op.controller.signal });
      applyCampaign(result, reference);
      if (!active(op)) return;
      setAnswer(result.text); setAnswerLanguage(result.language); setStage('ready');
    } catch (e) { fail(op, e); } finally { done(op); }
  }
  async function saveProfile(event:React.FormEvent){event.preventDefault();const name=merchantName.trim(),store=merchantStore.trim();if(!name||!store)return;if(await propsRef.current.onSaveMerchant(name,store))void welcome({...propsRef.current.getSnapshot(),owner_name:name,store_name:store});}
  function fail(op: Operation, e: unknown) {
    if (!active(op)) return;
    setError(microphoneError(e)); setStage('ready');
  }
  function done(op: Operation) { if (operation.current === op) { operation.current = null; clearTimer(); } }
  async function finishCapture() {
    const op = operation.current, captured = recorder.current;
    if (!op || !captured || !active(op)) return;
    recorder.current = null; clearTimer(); setStage('transcribing'); boundRequest(op);
    const language = propsRef.current.preferences.language;
    try {
      const wav = await captured.stop();
      if (!active(op)) return;
      const result = await checkedJson(await fetch(`/api/speech/transcribe?language=${language}`, { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: wav, signal: op.controller.signal }));
      if (!active(op)) return;
      if (typeof result.text !== 'string' || !result.text.trim()) throw new Error('I didn’t catch your question. Please try again.');
      setTranscript(result.text);
      await askAndSpeak(result.text, language, op);
    } catch (e) { fail(op, e); } finally { done(op); }
  }
  finishRef.current = () => { void finishCapture(); };
  async function startCapture() {
    setOpen(true);
    if (busy) return;
    if (checking || configured === false) { setStage('idle'); return; }
    const op = begin(); setStage('permission');
    let heardSpeech = false, lastSpeech = 0, lastLevelUpdate = 0;
    try {
      const capture = await recordVoice({
        deviceId: propsRef.current.preferences.input, signal: op.controller.signal,
        onLevel(rms, elapsed) {
          if (!active(op)) return;
          if (rms > 0.012) { heardSpeech = true; lastSpeech = elapsed; }
          if (elapsed - lastLevelUpdate > 0.1) { setLevel(Math.min(1, rms * 8)); setSeconds(Math.floor(elapsed)); lastLevelUpdate = elapsed; }
          if (heardSpeech && elapsed > 1 && elapsed - lastSpeech > 1.5) finishRef.current();
        },
        onLimit: () => finishRef.current(),
        onDisconnected: () => {
          if (!active(op)) return;
          cancelActive(); setStage('ready'); setError('Your microphone disconnected. Reconnect it or select another in Audio settings.');
        },
      });
      if (!active(op)) { capture.cancel(); return; }
      recorder.current = capture; setInputLabel(capture.inputLabel); setStage('listening'); void refreshDevices();
      timer.current = setTimeout(() => finishRef.current(), 30_000);
    } catch (e) { fail(op, e); done(op); }
  }
  startRef.current=()=>{void startCapture();};
  async function askTyped(event: React.FormEvent) {
    event.preventDefault();
    if (!typed.trim() || busy || !configured) return;
    const question = typed, op = begin(); setTranscript(question); boundRequest(op);
    try { await askAndSpeak(question, propsRef.current.preferences.language, op); }
    catch (e) { fail(op, e); } finally { done(op); }
  }
  async function retryVoice() {
    if (!answer || busy) return;
    cancelActive(); clearAudio(); setError('');
    const op = { id: ++sequence.current, controller: new AbortController() }; operation.current = op; boundRequest(op);
    try { await speak(answer, answerLanguage, op); } catch (e) { fail(op, e); } finally { done(op); }
  }
  async function chooseSpeaker() {
    setDeviceNote('');
    const media = navigator.mediaDevices as OutputDevices;
    if (!media?.selectAudioOutput) { setDeviceNote('Choose Bluetooth in your laptop’s Sound → Output settings, or select an available speaker below.'); return; }
    try {
      const chosen = await media.selectAudioOutput();
      if (alive.current) { setPreferences(p => ({ ...p, output: chosen.deviceId })); await refreshDevices(); }
    } catch { if (alive.current) setDeviceNote('Speaker selection was not changed. You can keep using the system output.'); }
  }
  const inputOptions = devices.filter(device => device.kind === 'audioinput' && device.deviceId && device.deviceId !== 'default');
  const outputOptions = devices.filter(device => device.kind === 'audiooutput' && device.deviceId && device.deviceId !== 'default');
  const currentPlayback = (element: HTMLAudioElement) => alive.current && !!currentUrl.current && element.currentSrc === currentUrl.current;

  return <>
    <button ref={trigger} className="button speech-trigger" disabled={checking||profileLoading} onClick={openAssistant} aria-label="Ask your store" title="Your business assistant"><Mic size={17}/><span>Ask your store</span></button>
    <audio ref={audio} preload="auto" aria-label="Spoken store update" onPlay={e => { if (currentPlayback(e.currentTarget)) { setStage('speaking'); setPlaybackNote(''); } }} onEnded={e => { if (currentPlayback(e.currentTarget)){setStage('ready');if(autoListenNext.current&&openRef.current){autoListenNext.current=false;startRef.current();}} }} onError={e => { if (currentPlayback(e.currentTarget)) {autoListenNext.current=false; setStage('ready'); setPlaybackNote('Could not play the reply. Check your speaker and try Play reply.'); } }}/>
    {open && <div className="modal-backdrop voice-backdrop" onMouseDown={e => { if (e.target === e.currentTarget) close(); }}>
      <div ref={panel} className="modal voice-modal" role="dialog" aria-modal="true" aria-labelledby={titleId}>
        <div className="voice-head"><div><span className="voice-brand"><Mic size={16}/>Ask your store</span><h2 id={titleId}>{labels[stage]}</h2></div><button className="icon-button" aria-label="Close voice assistant" onClick={close}><X size={19}/></button></div>
        <div className="voice-body">
          {profileOpen?<form className="voice-profile" onSubmit={saveProfile}><p>What should I call you?</p><label className="field">Your name<input autoComplete="given-name" maxLength={80} required value={merchantName} onChange={e=>setMerchantName(e.target.value)}/></label><label className="field">Store name<input maxLength={120} required value={merchantStore} onChange={e=>setMerchantStore(e.target.value)}/></label><button className="button button-primary" disabled={!merchantName.trim()||!merchantStore.trim()}>Meet your assistant</button></form>:<>
          <div className={`voice-orb ${stage}`} style={{ '--voice-level': level } as CSSProperties} aria-hidden="true">{working || stage === 'permission' ? <LoaderCircle size={30} className="speech-spinner"/> : stage === 'speaking' ? <Volume2 size={31}/> : stage === 'ready' && answer ? <Check size={29}/> : <Mic size={30}/>}</div>
          <div className="voice-prompt" role="status" aria-live="polite">{stage === 'listening' ? <><strong>Boliyé. Main sun rahi hoon.</strong><span>Pause when you’re done, or tap below. · {seconds}s / 30s</span></> : stage === 'permission' ? <><strong>Choose Allow in your browser.</strong><span>We only listen while this panel is recording.</span></> : working ? <><strong>{stage === 'transcribing' ? 'Listening to your words.' : stage === 'thinking' ? 'Getting your request ready.' : 'Your update will play through your selected speaker.'}</strong><span>{sendingCampaign.current ? 'Closing this panel does not cancel campaign delivery.' : 'You can cancel at any time.'}</span></> : stage === 'speaking' ? <><strong>Playing through your selected speaker.</strong><span>AI voice · Based on your dashboard</span></> : !answer ? <><strong>“Status kya hai?”</strong><span>Ask about sales, profit, orders, or stock.</span></> : <span>Ask another question whenever you’re ready.</span>}</div>
          {checking && <p className="voice-note" role="status">Connecting to your local voice service…</p>}
          {connectionError && <div className="voice-error" role="alert"><p>{connectionError}</p><button className="text-button" onClick={() => void checkConnection()}><RefreshCw size={13}/>Try connection again</button></div>}
          {error && <p className="voice-error" role="alert">{error}</p>}
          {transcript && <div className="voice-question"><span>You asked</span><p>{transcript}</p></div>}
          {answer && <div className="voice-answer"><p lang={answerLanguage}>{answer}</p>{!busy && <button className="text-button" onClick={() => audioUrl ? void playReply() : void retryVoice()}><Play size={14}/>{audioUrl ? 'Play reply' : 'Try voice again'}</button>}</div>}
          {savedCampaign && <section className="voice-campaign" aria-label="Telegram campaign">
            <div className="voice-campaign-heading"><strong>Telegram campaign</strong><span>{campaign ? ({preparing:'Preparing',needs_details:'Needs details',no_subscribers:'Waiting for subscribers',draft:'Not sent',queued:'Queued',in_progress:'Sending',completed:'Sent',completed_with_issues:'Delivery needs attention'}[campaign.status]) : savedCampaign.not_dispatched ? 'Not sent' : 'Delivery not confirmed'}</span></div>
            {campaign?.campaign && <p className="voice-campaign-message">{campaign.campaign.text}</p>}
            {campaign && <p className="voice-campaign-audience">{campaign.subscribed_customer_count} subscribed / {campaign.eligible_phone_count} eligible customers{campaign.campaign?.launched_at ? ` · ${campaign.campaign.delivery_counts.sent} of ${campaign.campaign.recipient_count} sent` : ''}</p>}
            {campaign?.status === 'no_subscribers' && <p className="voice-campaign-help">Customers must open {campaign.bot_username ? <a href={`https://t.me/${campaign.bot_username}`} target="_blank" rel="noreferrer">@{campaign.bot_username}</a> : 'your Telegram bot'}, send <code>/subscribe</code> and tap Share contact. Then ask the assistant to launch the offer again.</p>}
            {!campaign && <p className="voice-campaign-help">{savedCampaign.not_dispatched ? 'This request was rejected before sending. Correct it and ask again.' : 'Closing this panel does not cancel a send. Check its saved delivery status before requesting another campaign.'}</p>}
            {!savedCampaign.not_dispatched && <button className="text-button" disabled={busy || sendingCampaign.current} onClick={() => void refreshCampaign()}><RefreshCw size={13}/>Check delivery</button>}
          </section>}
          {playbackNote && <p className="voice-note" role="status">{playbackNote}</p>}
          <div className="voice-main-actions">{stage === 'listening' ? <button className="button button-primary" onClick={() => void finishCapture()}><Square size={15}/>Done speaking</button> : stage === 'permission' || working ? <button className="button" onClick={() => { cancelActive(); setStage('idle'); }}><X size={15}/>{sendingCampaign.current ? 'Stop waiting' : 'Cancel'}</button> : stage === 'speaking' ? <button className="button" onClick={() => { autoListenNext.current=false;audio.current?.pause(); setStage('ready'); }}><Square size={15}/>Stop reply</button> : <button className="button button-primary" onClick={() => void startCapture()} disabled={checking || configured === false}><Mic size={17}/>{answer || error ? 'Speak now' : 'Tap to speak'}</button>}</div>
          <details className="voice-settings"><summary><Settings2 size={14}/>Audio settings<span>{preferences.language === 'hi' ? 'हिन्दी' : preferences.language === 'kn' ? 'ಕನ್ನಡ' : 'English'}</span><ChevronDown size={14}/></summary><div className="voice-settings-body"><label className="field">Speak and reply in<select value={preferences.language} onChange={e => setPreferences(p => ({ ...p, language: e.target.value as Language }))} disabled={busy}><option value="hi">हिन्दी · Hindi</option><option value="en">English</option><option value="kn">ಕನ್ನಡ · Kannada</option></select></label><label className="field">Microphone<select aria-label="Microphone" value={preferences.input} onChange={e => setPreferences(p => ({ ...p, input: e.target.value }))} disabled={busy}><option value="">System microphone</option>{preferences.input && !inputOptions.some(d => d.deviceId === preferences.input) && <option value={preferences.input}>Previously selected microphone (unavailable)</option>}{inputOptions.map((d, i) => <option key={d.deviceId} value={d.deviceId}>{d.label || `Microphone ${i + 1}`}</option>)}</select></label><label className="field">Speaker<select aria-label="Speaker" value={preferences.output} disabled={busy || stage === 'speaking'} onChange={e => { setPreferences(p => ({ ...p, output: e.target.value })); setPlaybackNote(''); }}><option value="">System speaker</option>{preferences.output && !outputOptions.some(d => d.deviceId === preferences.output) && <option value={preferences.output}>Previously selected speaker (unavailable)</option>}{outputOptions.map((d, i) => <option key={d.deviceId} value={d.deviceId}>{d.label || `Speaker ${i + 1}`}</option>)}</select></label><button className="text-button" disabled={busy || stage === 'speaking'} onClick={() => void chooseSpeaker()}><Volume2 size={14}/>Choose speaker</button><p>For Bluetooth, choose your device here or in your laptop’s sound settings. A speaker without a microphone uses your laptop’s mic.</p>{stage === 'listening' && <p>Listening with {inputLabel}.</p>}{deviceNote && <p role="status">{deviceNote}</p>}</div></details>
          <details className="voice-type"><summary>Prefer to type?</summary><form onSubmit={e => void askTyped(e)}><input aria-label="Type a store question" placeholder="Aaj ka profit kitna hai?" value={typed} maxLength={500} onChange={e => setTyped(e.target.value)} disabled={busy}/><button className="button" disabled={busy || !configured || !typed.trim()} type="submit">Ask</button></form></details>
          <p className="voice-disclosure">Your AI business assistant{sourceDate?` · ${sourceDate}`:''}. Supplier requests start a call to your saved supplier. Explicit campaign requests send real Telegram offers to subscribed customers.</p>
          </>}
        </div>
      </div>
    </div>}
  </>;
}
