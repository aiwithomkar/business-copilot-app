import type { CallLanguage, DirectVoiceRequest } from './calling';

export type VoiceHandoff = { id: string; original_transcript: string; language: CallLanguage };
export type DirectCallReference = { key: string; mode: 'demo' | 'live' };
export const DIRECT_CALL_KEY = 'kana-direct-call-v1';
const RETRY_KEY = 'kana-direct-call-retry-v1';
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function readDirectCall(): DirectCallReference | null {
  try {
    const value = JSON.parse(localStorage.getItem(DIRECT_CALL_KEY) || 'null');
    if (!value || typeof value.key !== 'string' || !UUID.test(value.key) || !['demo','live'].includes(value.mode)) return null;
    return {key:value.key,mode:value.mode};
  } catch { return null; }
}
export function rememberDirectCall(value: DirectCallReference) {
  const encoded=JSON.stringify(value);
  localStorage.setItem(DIRECT_CALL_KEY,encoded);
  if(localStorage.getItem(DIRECT_CALL_KEY)!==encoded)throw new Error('Enable browser storage to keep track of this call without dialing twice.');
}
export function rememberVoiceRequest(key:string,request:DirectVoiceRequest){
  sessionStorage.setItem(RETRY_KEY,JSON.stringify({key,request}));
}
export function readVoiceRequest(key:string):DirectVoiceRequest|null{
  try{
    const v=JSON.parse(sessionStorage.getItem(RETRY_KEY)||'null'),r=v?.request;
    if(v?.key!==key||!r||typeof r.original_transcript!=='string'||!r.original_transcript.trim()||r.original_transcript.length>6000||typeof r.shop_name!=='string'||!r.shop_name.trim()||r.shop_name.length>150||typeof r.owner_name!=='string'||!r.owner_name.trim()||r.owner_name.length>150||!['hi','en','kn'].includes(r.language)||!['demo','live'].includes(r.expected_mode))return null;
    return {original_transcript:r.original_transcript,shop_name:r.shop_name,owner_name:r.owner_name,language:r.language,expected_mode:r.expected_mode};
  }catch{return null;}
}
export function forgetVoiceRequest(){sessionStorage.removeItem(RETRY_KEY);}
export function voiceRequest(text:string, language:CallLanguage, shop:string, owner:string, mode:'demo'|'live'):DirectVoiceRequest {
  if(!text.trim()||text.length>6000)throw new Error('Please give a short spoken request for your supplier.');
  if(!owner.trim()||!shop.trim())throw new Error('Save your name and store name in Settings first.');
  // Preserve the original transcript; never replace it with a generated order summary.
  return {original_transcript:text,language,shop_name:shop,owner_name:owner,expected_mode:mode};
}
