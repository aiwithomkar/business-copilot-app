export type CallLanguage = 'hi' | 'en' | 'kn';
export type SupplierContact = { id: string; name: string; phone: string; language: CallLanguage; aliases?: string[] };
export type CallCapabilities = {
  mode: 'demo' | 'live'; calls_configured: boolean; assistant_configured: boolean; transcription_configured: boolean;
  merchant_name?: string;
  direct_context?: boolean;
  default_supplier?: { configured: boolean; id: string | null; name: string | null };
};
export type SupplyItem = { name: string; quantity: number | string; unit: string };
export type SupplyProposal = { supplier_id: string | null; items: SupplyItem[]; delivery_window: string | null; special_instructions: string; clarification: string | null };
export type SupplyOrder = {
  supplier_id: string; shop_name: string; owner_name: string; language: CallLanguage;
  items: SupplyItem[]; delivery_address: string; delivery_window: string;
  special_instructions: string; order_mode: 'place_order' | 'quote_only';
  max_total_inr: string | null; original_transcript: string;
  call_purpose?: 'order' | 'conversation';
};
export type SavedSupplyOrder = SupplyOrder & { id: string; supplier: SupplierContact; readback: string };
export type DirectVoiceRequest = {
  original_transcript: string; language: CallLanguage; shop_name: string;
  owner_name: string; expected_mode: 'demo' | 'live';
};
export type VoiceCallResult = { order: SavedSupplyOrder; call: SupplierCall };
export type VoiceCallRecovery = { order: SavedSupplyOrder; call: SupplierCall | null };
export type SupplierCall = {
  id: string; order_id: string; mode: 'demo' | 'live'; status: string;
  execution_id: string | null; summary: string | null; transcript: unknown;
  error: string | null; purchase_status: string; result_readback?: string;
  outcome?: { status?: string; label?: string; [key: string]: unknown };
};
export type PendingSupplierCall = { orderId: string; key: string; callId?: string; mode?: 'demo' | 'live' };
export const CALL_REFERENCE_KEY = 'kana-supplier-call-v1';
export const VOICE_PREFS_KEY = 'kana-voice-v1';
export const terminalCallStatuses = new Set(['completed', 'no-answer', 'busy', 'failed', 'canceled', 'stopped', 'error', 'balance-low']);
export const unresolvedCallStatuses = new Set(['submitting', 'dispatch_unknown']);

/** Only identifiers are persisted, never microphone recordings or provider credentials. */
export function readCallReference(): PendingSupplierCall | null {
  try {
    const value = JSON.parse(localStorage.getItem(CALL_REFERENCE_KEY) || 'null');
    const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    if (!value || typeof value.orderId !== 'string' || typeof value.key !== 'string' || !uuid.test(value.orderId) || !uuid.test(value.key) || (value.callId !== undefined && (typeof value.callId !== 'string' || !uuid.test(value.callId)))) return null;
    return { orderId: value.orderId, key: value.key, ...(value.callId ? { callId: value.callId } : {}), ...(value.mode === 'demo' || value.mode === 'live' ? {mode:value.mode} : {}) };
  } catch { return null; }
}
export function saveCallReference(value: PendingSupplierCall) {
  const encoded = JSON.stringify(value);
  localStorage.setItem(CALL_REFERENCE_KEY, encoded);
  if (localStorage.getItem(CALL_REFERENCE_KEY) !== encoded) throw new Error('Enable browser storage so this call can be recovered without dialing twice.');
}
export function readVoicePreferences(): {language: CallLanguage; input: string; output: string} {
  try {
    const p = JSON.parse(localStorage.getItem(VOICE_PREFS_KEY) || '{}');
    return { language: ['hi', 'en', 'kn'].includes(p.language) ? p.language : 'hi', input: typeof p.input === 'string' ? p.input : '', output: typeof p.output === 'string' ? p.output : '' };
  } catch { return { language: 'hi', input: '', output: '' }; }
}
export function orderProblem(order: SupplyOrder): string | null {
  if (!order.supplier_id) return 'Choose the supplier who should receive this call.';
  if (!order.owner_name.trim() || !order.shop_name.trim()) return 'Enter the owner and shop name in Shop details.';
  if (order.owner_name.length > 150 || order.shop_name.length > 150) return 'Keep the owner and shop names within 150 characters each.';
  if (order.original_transcript.length > 6000) return 'Keep the original request within 6,000 characters.';
  if (order.call_purpose === 'conversation') {
    if (!order.original_transcript.trim()) return 'Enter the exact words you want the supplier to hear.';
    if (order.items.length || order.order_mode !== 'quote_only' || order.max_total_inr !== null || order.delivery_address !== '' || order.delivery_window !== '' || order.special_instructions !== '') return 'A conversation request cannot authorize a purchase or add unreviewed order details.';
    return null;
  }
  if (!order.items.length || order.items.length > 30) return 'Add between 1 and 30 items.';
  for (const item of order.items) {
    if (!item.name.trim() || item.name.trim().length > 150 || !item.unit.trim() || item.unit.trim().length > 40) return 'Each item needs a name and unit, such as milk · 10 · litres.';
    if (!/^\d+(?:\.\d{1,3})?$/.test(String(item.quantity)) || Number(item.quantity) <= 0 || Number(item.quantity) > 100000) return 'Use positive quantities, with up to three decimal places.';
  }
  if (order.owner_name.trim().length > 150 || order.shop_name.trim().length > 150) return 'Keep the owner and shop names within 150 characters.';
  if (order.delivery_address.trim().length < 3) return 'Enter the delivery address.';
  if (order.delivery_address.trim().length > 1000) return 'Keep the delivery address within 1,000 characters.';
  if (!order.delivery_window.trim()) return 'Specify when you need delivery.';
  if (order.delivery_address.length > 1000 || order.delivery_window.length > 200 || order.special_instructions.length > 1000) return 'Keep the address and instructions within 1,000 characters, and delivery time within 200.';
  if (order.delivery_window.trim().length > 200) return 'Keep the delivery time within 200 characters.';
  if (order.special_instructions.trim().length > 1000 || order.original_transcript.trim().length > 6000) return 'Shorten the request or special instructions before calling.';
  if (order.order_mode === 'place_order' && (!order.max_total_inr || !/^\d+(?:\.\d{1,2})?$/.test(order.max_total_inr) || Number(order.max_total_inr) <= 0 || Number(order.max_total_inr) > 1000000)) return 'Set the maximum total, including tax and delivery, before placing an order.';
  return null;
}
export function callHeading(call: SupplierCall): string {
  if (call.mode === 'demo') return 'Test complete · no phone call';
  if (call.status === 'completed') return 'Supplier call finished';
  return ({ submitting: 'Checking the call request…', dispatch_unknown: 'Call status needs checking', queued: 'Calling your supplier…', initiated: 'Connecting…', ringing: 'Supplier’s phone is ringing…', 'in-progress': 'Speaking with your supplier…', 'call-disconnected': 'Preparing the call result…', 'no-answer': 'Supplier did not answer', busy: 'Supplier’s line was busy', failed: 'Call could not connect', 'balance-low': 'Bolna balance is too low', canceled: 'Call cancelled', stopped: 'Call stopped', error: 'Call could not finish' } as Record<string, string>)[call.status] || 'Waiting for a call update…';
}
export function fallbackCallReadback(call: SupplierCall, language: CallLanguage): string {
  const demo = call.mode === 'demo';
  if (language === 'hi') return demo ? 'टेस्ट पूरा हुआ। यह डेमो था; सप्लायर को कॉल नहीं किया गया और ऑर्डर नहीं लगा है।' : 'कॉल का अपडेट तैयार है। ऑर्डर की पुष्टि के लिए कॉल का परिणाम देखें।';
  if (language === 'kn') return demo ? 'ಪರೀಕ್ಷೆ ಪೂರ್ಣವಾಗಿದೆ. ಇದು ಮಾದರಿ ಮಾತ್ರ; ಪೂರೈಕೆದಾರರಿಗೆ ಕರೆ ಮಾಡಿಲ್ಲ ಮತ್ತು ಆದೇಶ ನೀಡಿಲ್ಲ.' : 'ಕರೆ ಮಾಹಿತಿ ಸಿದ್ಧವಾಗಿದೆ. ಆದೇಶದ ದೃಢೀಕರಣಕ್ಕಾಗಿ ಫಲಿತಾಂಶವನ್ನು ಪರಿಶೀಲಿಸಿ.';
  return demo ? 'Test complete. This was a simulation; no supplier was called and no order was placed.' : 'The call update is ready. Check the result for the order’s confirmation status.';
}
export async function callJson<T>(path: string, options: RequestInit = {}): Promise<T> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  options.signal?.addEventListener('abort', abort, { once: true });
  if (options.signal?.aborted) controller.abort();
  const timeout = setTimeout(abort, 65_000);
  try {
    const response = await fetch('/api/calling' + path, { ...options, signal: controller.signal, cache: 'no-store', headers: { ...(options.body ? {'Content-Type':'application/json'} : {}), ...options.headers } });
    const body = await response.json().catch(() => null);
    if (!response.ok) throw new Error(typeof body?.detail === 'string' ? body.detail : 'The calling service is unavailable. Please try again.');
    if (!body || typeof body !== 'object') throw new Error('The calling service returned an unreadable response.');
    return body as T;
  } catch (error) {
    if (controller.signal.aborted && !options.signal?.aborted) throw new Error('The request timed out. If a call was being sent, check its status before trying again.');
    throw error;
  } finally { clearTimeout(timeout); options.signal?.removeEventListener('abort', abort); }
}
