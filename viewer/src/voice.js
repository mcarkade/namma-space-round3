// Spoken walking directions through the browser's own speech engine; silent where it has none.
const synth = globalThis.speechSynthesis;
let enabled = true;
let last = '';

export const voiceAvailable = Boolean(synth && globalThis.SpeechSynthesisUtterance);

export function setVoice(on) {
  enabled = on;
  if (!on) synth?.cancel();
}

/** Speak a cue once; repeating the same cue stays silent until a different one is spoken. */
export function say(text) {
  if (!enabled || !voiceAvailable || !text || text === last) return;
  last = text;
  try {
    synth.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = 'en-IN';
    u.rate = 1.05;
    synth.speak(u);
  } catch {
    /* speech must never stop the directions */
  }
}

export function resetVoice() {
  last = '';
}
