// Tiny localStorage wrapper; storage can be blocked (private mode, iframes).
const KEY = 'namma-space-viewer';

export function loadSettings() {
  try {
    return JSON.parse(localStorage.getItem(KEY)) ?? {};
  } catch {
    return {};
  }
}

export function saveSettings(patch) {
  try {
    localStorage.setItem(KEY, JSON.stringify({ ...loadSettings(), ...patch }));
  } catch {
    /* ignore */
  }
}
