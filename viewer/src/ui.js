// Thin helpers over the static overlay markup in index.html.
export const $ = (id) => document.getElementById(id);

const SCREENS = ['loading', 'pause', 'map', 'error'];

/** Show exactly one full-screen overlay (or none). */
export function showScreen(name) {
  for (const s of SCREENS) $(s).hidden = s !== name;
}

export function setLoading({ name, text, fraction, ready }) {
  if (name !== undefined) {
    $('scene-name').textContent = name;
    document.title = `${name} · Namma Space`;
  }
  const bar = document.querySelector('#loading .bar');
  if (text !== undefined) $('bar-text').textContent = text;
  if (fraction !== undefined) {
    const indeterminate = fraction === null;
    bar.classList.toggle('indeterminate', indeterminate);
    if (!indeterminate) {
      $('bar-fill').style.width = `${Math.round(fraction * 100)}%`;
      bar.setAttribute('aria-valuenow', String(Math.round(fraction * 100)));
    }
  }
  if (ready !== undefined) {
    $('loading').classList.toggle('ready', ready);
    $('start').disabled = !ready;
    $('start').textContent = ready ? 'Start' : 'Loading…';
  }
}

export function showError(title, text) {
  $('error-title').textContent = title;
  $('error-text').textContent = text;
  showScreen('error');
  $('hud').hidden = true;
  $('touch').hidden = true;
}

let toastTimer = 0;
export function toast(text, ms = 3200) {
  const el = $('toast');
  el.textContent = text;
  el.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('on'), ms);
}

let flashTimer = 0;
export function flashFloor(name) {
  const el = $('floor-flash');
  el.textContent = name;
  el.classList.add('on');
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => el.classList.remove('on'), 1600);
}

export const mb = (bytes) => (bytes / 1048576).toFixed(bytes < 10485760 ? 2 : 1);
