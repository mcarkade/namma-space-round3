import { $ } from './ui.js';
import { CATEGORIES } from './pois.js';
import { PlanCanvas } from './plan-canvas.js';
import { POINT_GROUPS, floorName, floorNumber, newFloor, placeNameKey, readPlaceDraft, readPlan, scaleFromPoints, validateWalkable, writePlan } from './plan.js';

const STORAGE_KEY = 'namma-space:plan-editor';
const idle = () => ({ tool: 'select', points: [] });
const blank = () => ({ floors: [], pending: [], active: null, action: idle() });
const canvas = $('plan-canvas');
const board = new PlanCanvas(canvas);
const images = new Map();
const history = [];
const dialog = $('plan-dialog');
const labels = new Map([...POINT_GROUPS, ['corridor', 'Corridor'], ['area', 'Open area']]);
const categoryNames = { room: 'Room', zone: 'Shared space', item: 'Item', facility: 'Facility' };
let draft = blank();
let selection, cursor, drag, submitDialog, database, skipClick;

try {
  const saved = JSON.parse(localStorage.getItem(STORAGE_KEY));
  if (Array.isArray(saved?.floors) && Array.isArray(saved.pending) && Array.isArray(saved.action?.points)) {
    draft = saved;
    selection = draft.action.selection;
  }
} catch {
  status('Browser storage is unavailable. Download the plan to keep a copy.', true);
}

const floor = () => draft.floors.find((entry) => entry.floor === draft.active);
const item = () => selection && floor()?.[selection.group]?.[selection.index];
const basename = (path) => path?.split('/').at(-1);
const isTrace = (tool) => tool === 'corridor' || tool === 'area';
const otherFloors = () => draft.floors.filter((entry) => entry.floor !== draft.active);
const pendingName = (entry) => typeof entry === 'string' ? entry : entry?.name;

function status(message, error = false) {
  $('plan-status').textContent = message;
  $('plan-status').dataset.error = String(error);
}

function persist(message) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(draft));
    if (message) status(message);
  } catch {
    status('The draft could not be saved on this device. Download the plan to keep a copy.', true);
  }
}

function remember(snapshot = structuredClone(draft)) {
  history.push(snapshot);
  if (history.length > 60) history.shift();
}

function change(apply, message) {
  remember();
  apply();
  persist(message ?? 'Draft saved on this device.');
  render();
}

function clearTool(tool = 'select') {
  draft.action = { tool, points: [] };
  cursor = null;
}

function useTool(tool, pendingIndex) {
  clearTool(tool);
  if (tool === 'place') draft.action.pendingIndex = pendingIndex;
  if (tool === 'centre') draft.action.selection = selection;
  else selection = null;
  persist();
  render();
  canvas.focus();
}

function undo() {
  if (!history.length) return;
  draft = history.pop();
  clearTool();
  selection = null;
  persist('Undid the last change.');
  render();
}

function chooseFloor(code) {
  if (code === draft.active) return;
  draft.active = code;
  selection = null;
  clearTool();
  persist();
  render();
}

function button(text, run, pressed) {
  const el = document.createElement('button');
  el.type = 'button';
  el.textContent = text;
  if (pressed !== undefined) el.setAttribute('aria-pressed', String(pressed));
  el.addEventListener('click', run);
  return el;
}

function choosePlace(group, index) {
  selection = { group, index };
  clearTool();
  persist();
  render();
}

function renderPlaces(current, hasImage) {
  const { action, pending } = draft;
  const unplaced = pending.flatMap((entry, i) => {
    if (entry.floor && entry.floor !== current.floor) return [];
    const el = button(pendingName(entry), () => useTool('place', i), action.tool === 'place' && action.pendingIndex === i);
    el.disabled = !hasImage;
    const badge = document.createElement('small');
    badge.textContent = 'Unplaced';
    el.append(badge);
    return el;
  });
  const placed = current.places.map(({ name }, index) => {
    const el = button(name, () => choosePlace('places', index), selection?.group === 'places' && selection.index === index);
    el.className = 'placed';
    el.disabled = !hasImage;
    return el;
  });
  $('place-count').hidden = !unplaced.length && !placed.length;
  $('place-count').textContent = `${placed.length} on this floor · ${unplaced.length} unplaced`;
  $('plan-places').replaceChildren(...unplaced, ...placed);
  const unmatched = current.unmatchedOcrLabels ?? [];
  const details = $('read-places-unmatched');
  details.hidden = !hasImage || !unmatched.length;
  details.querySelector('summary').textContent = `${unmatched.length} unmatched labels`;
  details.querySelector('ul').replaceChildren(...unmatched.map((label) => {
    const entry = document.createElement('li');
    entry.textContent = label;
    return entry;
  }));
}

function hint() {
  const { tool, points, pendingIndex } = draft.action;
  switch (tool) {
    case 'pan': return 'Drag to move the image. Scroll to zoom.';
    case 'scale': return ['Click one end of a known distance.', 'Click the other end of the distance.', 'Enter the measured distance in metres.'][points.length];
    case 'corridor': return 'Click points along the centre of the corridor. Double-click the last point or press Enter to finish.';
    case 'area': return 'Click the corners in order. Double-click the last corner or press Enter to finish.';
    case 'stairs': return 'Click where the stairs meet this floor.';
    case 'lifts': return 'Click the lift entrance.';
    case 'markers': return 'Click the position of the taped marker.';
    case 'place': return `Click the door for ${pendingName(draft.pending[pendingIndex])}.`;
    case 'centre': return `Click the centre of ${item()?.name}.`;
    default: return 'Select a mark to move or delete it. Scroll to zoom. Hold Space and drag to pan.';
  }
}

function redraw() {
  const { tool, points, pendingIndex } = draft.action;
  const preview = points.length === 2 && tool === 'scale' ? null : cursor;
  const name = tool === 'place' ? pendingName(draft.pending[pendingIndex]) : null;
  if (board.image) board.draw(floor(), selection, { tool, points, cursor: preview, name });
}

function render() {
  const current = floor();
  const image = images.get(current?.asset);
  const { tool, points } = draft.action;
  $('floor-list').replaceChildren(...draft.floors.map((entry) =>
    button(floorName(entry), () => chooseFloor(entry.floor), entry === current)));
  $('floor-details').hidden = $('place-list-section').hidden = !current;
  $('plan-tools').hidden = canvas.hidden = $('plan-hint').hidden = !image;
  $('plan-empty').hidden = Boolean(image);
  $('read-places').hidden = !image;
  $('empty-title').textContent = current ? 'Load a plan image' : 'Add your first floor';
  $('empty-help').textContent = current?.image
    ? `Choose or drop ${basename(current.image)}.`
    : current ? 'Choose or drop a photo or screenshot. If you have a PDF, take a screenshot first.' : 'Use the floor code from the survey.';
  $('empty-action').textContent = current ? 'Choose image' : 'Add floor';
  $('save-plan').disabled = !draft.floors.length;
  $('undo-plan').disabled = !history.length;
  if (current) {
    $('load-image').textContent = image ? 'Replace image' : 'Choose image';
    $('image-name').textContent = current.image ?? '';
    $('floor-scale').textContent = current.metres_per_unit
      ? `1 metre = ${Number((1 / current.metres_per_unit).toPrecision(3))} pixels`
      : 'Scale not set';
    renderPlaces(current, Boolean(image));
  }
  const selected = item();
  $('selection').hidden = !selected;
  if (selected) {
    $('selected-name').textContent = selected.name ?? labels.get(selected.kind ?? selection.group);
    $('selected-help').textContent = selected.width_m !== undefined
      ? `${selected.width_m} m wide. Drag the line or a point to adjust it.`
      : selected.id ? `Label ${selected.id}` : selected.name ? 'Drag the door or centre to move it.' : 'Drag the area or a corner to adjust it.';
    $('edit-selection').hidden = selected.kind === 'area';
    $('set-centre').hidden = !selected.name;
  }
  for (const el of $('drawing-tools').querySelectorAll('button')) {
    el.setAttribute('aria-pressed', String(el.dataset.tool === tool));
    el.disabled = el.dataset.tool === 'corridor' && !current?.metres_per_unit;
    el.title = el.disabled ? 'Set the scale before tracing a corridor' : '';
  }
  $('finish-shape').hidden = !image || !(isTrace(tool) || (tool === 'scale' && points.length === 2));
  $('finish-shape').textContent = tool === 'scale' ? 'Enter distance' : 'Finish trace';
  $('finish-shape').disabled = isTrace(tool) && points.length < (tool === 'corridor' ? 2 : 3);
  $('cancel-tool').hidden = !image || ['select', 'pan'].includes(tool);
  $('remove-name').hidden = tool !== 'place';
  $('plan-hint').textContent = hint();
  canvas.dataset.tool = tool;
  board.setImage(image);
  redraw();
}

function field(name, label, options = {}) {
  const el = document.createElement('label');
  el.className = 'plan-form-field';
  el.append(label);
  const input = options.choices ? document.createElement('select') :
    document.createElement(options.rows ? 'textarea' : 'input');
  input.name = name;
  if (options.choices) {
    input.replaceChildren(...options.choices.map(([value, title]) => new Option(title, value)));
    input.multiple = Boolean(options.multiple);
    if (input.multiple) {
      input.size = Math.min(4, options.choices.length);
      for (const option of input.options) option.selected = options.value.includes(option.value);
    }
  } else if (options.rows) {
    input.rows = options.rows;
  } else {
    input.type = options.type ?? 'text';
    input.autocomplete = 'off';
    if (input.type === 'number') input.step = 'any';
  }
  input.required = Boolean(options.required);
  input.placeholder = options.placeholder ?? '';
  if (!input.multiple) input.value = options.value ?? '';
  el.append(input);
  return el;
}

function form(title, action, fields, save) {
  $('plan-dialog-title').textContent = title;
  $('plan-form-fields').replaceChildren(...fields);
  $('plan-form-error').hidden = true;
  $('submit-dialog').textContent = action;
  submitDialog = save;
  dialog.showModal();
  $('plan-form-fields').querySelector('input, textarea, select')?.focus();
}

$('plan-form').addEventListener('submit', (event) => {
  event.preventDefault();
  try {
    submitDialog(new FormData(event.currentTarget));
    dialog.close();
  } catch (error) {
    $('plan-form-error').textContent = error.message;
    $('plan-form-error').hidden = false;
  }
});
$('dismiss-dialog').addEventListener('click', () => dialog.close());

function addFloor() {
  form('Add floor', 'Add floor', [
    field('code', 'Survey floor code', { required: true, placeholder: 'GF, FF, SF…' }),
    field('name', 'Name shown in the editor (optional)', { placeholder: 'First floor' }),
  ], (data) => {
    const entry = newFloor(data.get('code'), data.get('name'), draft.floors);
    change(() => {
      draft.floors.push(entry);
      draft.floors.sort((a, b) => floorNumber(a.floor) - floorNumber(b.floor));
      draft.active = entry.floor;
      selection = null;
      clearTool();
    });
  });
}

function pasteNames() {
  form('Paste place names', 'Add names', [field('names', 'One name per line', { rows: 8, required: true })], (data) => {
    const names = data.get('names').split(/\r?\n/).map((name) => name.trim()).filter(Boolean);
    if (!names.length) throw new Error('Enter at least one place name.');
    change(() => {
      draft.pending.push(...names);
      clearTool();
    });
  });
}

function scaleDialog() {
  const { points } = draft.action;
  form('Set the scale', 'Set scale', [field('metres', 'Distance between the points (m)', { type: 'number', required: true })], (data) => {
    const scale = scaleFromPoints(...points, Number(data.get('metres')));
    change(() => {
      floor().metres_per_unit = scale;
      clearTool();
    });
  });
}

function finishShape() {
  const { tool: kind, points } = draft.action;
  if (kind === 'scale' && points.length === 2) return scaleDialog();
  if (!isTrace(kind)) return;
  try {
    validateWalkable({ kind, points, width_m: 1 });
  } catch (error) {
    status(error.message, true);
    return;
  }
  if (kind === 'corridor') {
    form('Finish corridor', 'Add corridor', [field('width', 'Corridor width (m)', { type: 'number', required: true })], (data) => {
      const shape = { kind, points, width_m: Number(data.get('width')) };
      validateWalkable(shape);
      addItem('walkable', shape);
    });
  } else addItem('walkable', { kind, points });
}

function addItem(group, value) {
  change(() => {
    const list = floor()[group];
    list.push(value);
    selection = { group, index: list.length - 1 };
    clearTool();
  });
}

function featureDialog(group, entry, editing = false) {
  const label = labels.get(group);
  const fields = [field('id', 'Label from the survey', { required: true, value: entry.id })];
  if (group === 'stairs') {
    const choices = new Map(otherFloors().map((other) => [other.floor, floorName(other)]));
    for (const code of entry.to ?? []) if (!choices.has(code)) choices.set(code, floorName({ floor: code }));
    if (choices.size) {
      fields.push(field('to', choices.size > 1 ? 'Leads to (hold Ctrl or Command to select more than one)' : 'Leads to', {
        choices: [...choices], multiple: choices.size > 1, required: true,
        value: choices.size > 1 ? entry.to ?? [] : choices.keys().next().value,
      }));
    } else {
      fields.push(field('to', 'Survey code of the floor it leads to', { required: true, placeholder: 'FF' }));
    }
  }
  form(editing ? `Edit ${label.toLowerCase()}` : `Add ${label.toLowerCase()}`, editing ? 'Save' : 'Add', fields, (data) => {
    const id = data.get('id').trim();
    if (!id) throw new Error('Enter a label from the survey.');
    if (floor()[group].some((other) => other !== entry && other.id === id)) throw new Error('This label is already used on this floor.');
    const next = { id, at: entry.at };
    if (group === 'stairs') {
      const to = data.getAll('to').map((value) => value.trim().toUpperCase());
      if (!to.length || to.some((code) => floorNumber(code) === null || floorNumber(code) === floorNumber(floor().floor))) {
        throw new Error('Choose which other floor the stairs lead to.');
      }
      next.to = to;
    }
    if (editing) change(() => Object.assign(entry, next));
    else addItem(group, next);
  });
}

function editSelection() {
  const selected = item();
  if (!selected) return;
  if (selection.group === 'places') {
    form('Edit place', 'Save', [
      field('name', 'Place name', { value: selected.name, required: true }),
      field('category', 'Category', { choices: CATEGORIES.map((c) => [c, categoryNames[c]]), value: selected.category }),
      field('aliases', 'Other names, separated by commas', { value: selected.aliases.join(', ') }),
    ], (data) => {
      const name = data.get('name').trim();
      if (!name) throw new Error('Enter a place name.');
      change(() => Object.assign(selected, {
        name,
        category: data.get('category'),
        aliases: data.get('aliases').split(',').map((a) => a.trim()).filter(Boolean),
      }));
    });
  } else if (selected.kind === 'corridor') {
    form('Edit corridor', 'Save', [field('width', 'Corridor width (m)', { type: 'number', required: true, value: selected.width_m })], (data) => {
      const width_m = Number(data.get('width'));
      validateWalkable({ ...selected, width_m });
      change(() => { selected.width_m = width_m; });
    });
  } else if (!selected.kind) featureDialog(selection.group, selected, true);
}

function deleteSelection() {
  const selected = item();
  if (!selected) return;
  change(() => {
    floor()[selection.group].splice(selection.index, 1);
    if (selected.name) draft.pending.push(selected.fromPlanReader ? { name: selected.name, floor: floor().floor } : selected.name);
    selection = null;
    clearTool();
  });
}

function imageStore() {
  database ??= new Promise((resolve, reject) => {
    const request = indexedDB.open(STORAGE_KEY, 1);
    request.onupgradeneeded = () => request.result.createObjectStore('images');
    request.onsuccess = () => resolve(request.result);
    request.onerror = request.onblocked = () => reject(new Error('Image storage is unavailable.'));
  });
  return database;
}

async function storedImage(id, file) {
  const db = await imageStore();
  return new Promise((resolve, reject) => {
    const transaction = db.transaction('images', file ? 'readwrite' : 'readonly');
    const store = transaction.objectStore('images');
    const request = file ? store.put(file, id) : store.get(id);
    transaction.oncomplete = () => resolve(request.result);
    transaction.onabort = () => reject(transaction.error);
  });
}

async function decodeImage(file) {
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

async function acceptImage(file) {
  const current = floor();
  if (!file || !current) return;
  if (!file.type.startsWith('image/')) return status('Choose an image. If you have a PDF, take a screenshot first.', true);
  const previousImage = images.get(current.asset);
  if (current.image && !previousImage && basename(current.image) !== file.name) {
    return status(`Choose ${basename(current.image)}. The marks in this plan use that image.`, true);
  }
  let image;
  try {
    image = await decodeImage(file);
  } catch {
    return status('This image could not be opened. Choose a photo or screenshot.', true);
  }
  const hasMarks = current.metres_per_unit || ['walkable', 'places', ...POINT_GROUPS.map(([key]) => key)].some((key) => current[key].length);
  if (hasMarks && previousImage && (previousImage.naturalWidth !== image.naturalWidth || previousImage.naturalHeight !== image.naturalHeight)) {
    return status('Choose an image with the same dimensions so the scale and marks stay in place.', true);
  }
  const asset = crypto.randomUUID?.() ?? `plan-${Date.now()}-${Math.random().toString(36).slice(2)}`;
  let saved = true;
  try {
    await storedImage(asset, file);
  } catch {
    saved = false;
  }
  if (!draft.floors.includes(current) || images.get(current.asset) !== previousImage) return;
  images.set(asset, image);
  change(() => {
    current.asset = asset;
    current.image = previousImage ? file.name : current.image ?? file.name;
    delete current.unmatchedOcrLabels;
    if (current === floor()) {
      clearTool(current.metres_per_unit ? 'select' : 'scale');
      selection = null;
    }
  });
  if (!saved) status('This image is open, but the browser could not keep it. Choose it again after reloading.', true);
}

async function restoreImages() {
  await Promise.all(draft.floors.map(async ({ asset }) => {
    if (!asset || images.has(asset)) return;
    try {
      const file = await storedImage(asset);
      if (file) images.set(asset, await decodeImage(file));
    } catch {
      // A missing image can be chosen again without losing the marks.
    }
  }));
  render();
}

async function openPlan(file) {
  if (!file) return;
  try {
    const floors = readPlan(await file.text());
    change(() => {
      draft = { ...blank(), floors, active: floors[0].floor };
      selection = null;
    }, 'Plan opened. Choose the matching image for each floor.');
  } catch (error) {
    status(error.message, true);
  }
}

async function importReadPlaces(file) {
  const current = floor();
  const asset = current?.asset;
  const image = images.get(asset);
  if (!file || !image) return;
  try {
    const json = await file.text();
    if (floor() !== current || current.asset !== asset) return;
    const { places, missing, unmatched } = readPlaceDraft(json, current, image.naturalWidth, image.naturalHeight);
    const placedNames = new Set(current.places.map(({ name }) => placeNameKey(name)));
    change(() => {
      for (const place of places) {
        const key = placeNameKey(place.name);
        if (placedNames.has(key)) continue;
        current.places.push({ ...place, fromPlanReader: true });
        placedNames.add(key);
        const pendingIndex = draft.pending.findIndex((entry) =>
          (!entry.floor || entry.floor === current.floor) && placeNameKey(pendingName(entry)) === key);
        if (pendingIndex !== -1) draft.pending.splice(pendingIndex, 1);
      }
      for (const name of missing) {
        const key = placeNameKey(name);
        if (placedNames.has(key) || draft.pending.some((entry) =>
          entry.floor === current.floor && placeNameKey(pendingName(entry)) === key)) continue;
        const index = draft.pending.findIndex((entry) => typeof entry === 'string' && placeNameKey(entry) === key);
        const entry = { name, floor: current.floor };
        if (index === -1) draft.pending.push(entry);
        else draft.pending[index] = entry;
      }
      current.unmatchedOcrLabels = unmatched;
      clearTool();
      selection = null;
    }, places.length ? 'Review the draft pins. Drag each pin to its door if needed.' : 'No places were read. Add the missing places by hand.');
  } catch (error) {
    status(`${error.message} You can still add places by hand.`, true);
  }
}

function savePlan() {
  try {
    const json = writePlan(draft.floors);
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([json], { type: 'application/json' }));
    link.download = 'plan.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    status(draft.pending.length ? `Downloaded plan.json. ${draft.pending.length} unplaced names are still in the draft.` : 'Downloaded plan.json.');
  } catch (error) {
    status(error.message, true);
  }
}

$('add-floor').addEventListener('click', addFloor);
$('empty-action').addEventListener('click', () => floor() ? $('image-file').click() : addFloor());
$('load-image').addEventListener('click', () => $('image-file').click());
$('paste-places').addEventListener('click', pasteNames);
$('read-places').addEventListener('click', () => {
  status('Choose the draft JSON made by pipeline/plan_read.py.');
  $('read-places-file').click();
});
$('open-plan').addEventListener('click', () => $('plan-file').click());
$('save-plan').addEventListener('click', savePlan);
$('undo-plan').addEventListener('click', undo);
$('edit-selection').addEventListener('click', editSelection);
$('delete-selection').addEventListener('click', deleteSelection);
$('set-centre').addEventListener('click', () => useTool('centre'));
$('finish-shape').addEventListener('click', finishShape);
$('cancel-tool').addEventListener('click', () => useTool('select'));
$('remove-name').addEventListener('click', () => change(() => {
  draft.pending.splice(draft.action.pendingIndex, 1);
  clearTool();
}));
$('remove-floor').addEventListener('click', () => change(() => {
  draft.pending = draft.pending.map((entry) => entry.floor === draft.active ? entry.name : entry);
  draft.pending.push(...floor().places.map(({ name }) => name));
  draft.floors = draft.floors.filter((entry) => entry.floor !== draft.active);
  draft.active = draft.floors[0]?.floor ?? null;
  selection = null;
  clearTool();
}));
$('drawing-tools').addEventListener('click', (event) => {
  const tool = event.target.closest('button')?.dataset.tool;
  if (tool) useTool(tool);
});
for (const [id, open] of [['image-file', acceptImage], ['plan-file', openPlan], ['read-places-file', importReadPlaces]]) {
  $(id).addEventListener('change', (event) => {
    const [file] = event.target.files;
    event.target.value = '';
    open(file);
  });
}
const sheet = $('plan-sheet');
for (const type of ['dragenter', 'dragover', 'dragleave', 'drop']) {
  sheet.addEventListener(type, (event) => {
    event.preventDefault();
    sheet.classList.toggle('is-drop-target', type === 'dragenter' || type === 'dragover');
    if (type !== 'drop') return;
    if (!floor()) return status('Add a floor before dropping its image.', true);
    acceptImage(event.dataTransfer.files[0]);
  });
}

function canvasPoint(event) {
  const rect = canvas.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

function clickImage(p, detail) {
  if (!board.onImage(p)) return;
  const { tool, points, pendingIndex } = draft.action;
  if (tool === 'scale') {
    if (points.length < 2) {
      if (points.length === 1 && Math.hypot(p[0] - points[0][0], p[1] - points[0][1]) < 2 / board.view.scale) return;
      points.push(p);
      persist();
      render();
    }
    if (points.length === 2) scaleDialog();
  } else if (isTrace(tool)) {
    if (detail > 1) return finishShape();
    points.push(p);
    persist();
    render();
  } else if (tool === 'place') {
    change(() => {
      const [entry] = draft.pending.splice(pendingIndex, 1);
      const name = pendingName(entry);
      const list = floor().places;
      list.push({ name, category: 'room', aliases: [], at: p, door: p.slice(), fromPlanReader: Boolean(entry.floor) });
      selection = { group: 'places', index: list.length - 1 };
      clearTool();
    });
  } else if (tool === 'centre' && item()) {
    change(() => {
      item().at = p;
      clearTool();
    });
  } else if (labels.has(tool)) {
    featureDialog(tool, { at: p });
  }
}

function translate(entry, part, dx, dy) {
  const shift = ([x, y]) => [x + dx, y + dy];
  if (entry.points) {
    const points = entry.points.map((p, i) => part === undefined || part === i ? shift(p) : p);
    return points.every((p) => board.onImage(p)) ? { ...entry, points } : null;
  }
  const coupled = part === 'door' && entry.door[0] === entry.at[0] && entry.door[1] === entry.at[1];
  const at = part === 'at' || coupled ? shift(entry.at) : entry.at;
  const door = part === 'door' ? shift(entry.door) : entry.door;
  if (!board.onImage(at) || (door && !board.onImage(door))) return null;
  return { ...entry, at, ...(door && { door }) };
}

let panKey = false;
canvas.tabIndex = 0;
canvas.addEventListener('pointerdown', (event) => {
  if (!board.view || ![0, 1].includes(event.button) || drag) return;
  if (event.button === 1) event.preventDefault();
  const start = canvasPoint(event);
  const { tool } = draft.action;
  const pan = tool === 'pan' || panKey || event.button === 1;
  const hit = !pan && tool === 'select' ? board.pick(floor(), board.imagePoint(...start), selection) : null;
  drag = { id: event.pointerId, start, last: start, pan, hit, moved: false };
  skipClick = false;
  canvas.setPointerCapture(event.pointerId);
});
canvas.addEventListener('pointermove', (event) => {
  if (!board.view) return;
  const p = canvasPoint(event);
  const at = board.imagePoint(...p);
  cursor = board.onImage(at) ? at : null;
  if (drag?.id === event.pointerId && (drag.pan || drag.hit)) {
    if (!drag.moved && Math.hypot(p[0] - drag.start[0], p[1] - drag.start[1]) >= 3) {
      drag.moved = true;
      if (drag.hit) {
        drag.before = structuredClone(draft);
        selection = drag.hit;
        drag.original = item();
      }
      canvas.classList.add('is-dragging');
    }
    if (drag.moved && drag.pan) board.pan(p[0] - drag.last[0], p[1] - drag.last[1]);
    if (drag.moved && drag.hit) {
      const { group, index, part } = drag.hit;
      const next = translate(drag.original, part, (p[0] - drag.start[0]) / board.view.scale, (p[1] - drag.start[1]) / board.view.scale);
      if (next) floor()[group][index] = next;
    }
    drag.last = p;
  }
  redraw();
});
canvas.addEventListener('pointerleave', () => {
  cursor = null;
  redraw();
});
for (const type of ['pointerup', 'pointercancel']) {
  canvas.addEventListener(type, (event) => {
    if (drag?.id !== event.pointerId) return;
    const { hit, pan, moved, before, original } = drag;
    drag = null;
    skipClick = pan || moved;
    canvas.classList.remove('is-dragging');
    if (!pan && draft.action.tool === 'select' && type === 'pointerup') selection = hit;
    if (moved && hit && item() !== original) {
      if (type === 'pointercancel') {
        floor()[hit.group][hit.index] = original;
      } else {
        try {
          if (item().kind) validateWalkable(item());
          remember(before);
          persist('Draft saved on this device.');
        } catch (error) {
          floor()[hit.group][hit.index] = original;
          status(error.message, true);
        }
      }
    }
    if (hit || (!pan && draft.action.tool === 'select')) render();
  });
}
canvas.addEventListener('click', (event) => {
  if (board.view && !skipClick && !panKey && !['select', 'pan'].includes(draft.action.tool)) {
    clickImage(board.imagePoint(...canvasPoint(event)), event.detail);
  }
});
canvas.addEventListener('wheel', (event) => {
  event.preventDefault();
  if (drag) return;
  const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 300 : 1);
  board.zoom(Math.exp(-delta * 0.002), ...canvasPoint(event));
  redraw();
}, { passive: false });
for (const [id, action] of [['zoom-in', () => board.zoom(1.35)], ['zoom-out', () => board.zoom(1 / 1.35)], ['fit-image', () => board.fit()]]) {
  $(id).addEventListener('click', () => { action(); redraw(); });
}
window.addEventListener('keydown', (event) => {
  if (dialog.open || event.target.closest('input, textarea, select, [contenteditable]')) return;
  if (event.key === ' ' && event.target === canvas) {
    event.preventDefault();
    panKey = true;
  } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
    event.preventDefault();
    undo();
  } else if (event.key === 'Escape') {
    useTool('select');
  } else if (event.key === 'Enter' && event.target === canvas) {
    finishShape();
  } else if (event.key === 'Delete') {
    deleteSelection();
  }
});
window.addEventListener('keyup', (event) => { if (event.key === ' ') panKey = false; });
window.addEventListener('blur', () => { panKey = false; });
new ResizeObserver(() => {
  if (!drag) board.fit();
  redraw();
}).observe(sheet);

render();
restoreImages();
