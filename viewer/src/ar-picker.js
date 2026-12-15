import { searchPois } from './pois.js';
import { metres } from './navigation-ui.js';
import { $ } from './ui.js';

// Stay inside the WebXR overlay. Opening a native select can hide the camera and its controls.
export class ArPicker {
  constructor(onChoose) {
    this.onChoose = onChoose;
    this.panel = $('ar-picker');
    this.filter = $('ar-filter');
    this.list = $('ar-list');
    this.filter.addEventListener('input', () => this.render());
    $('ar-cancel').addEventListener('click', () => this.close());
    this.panel.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') this.close();
    });
  }

  open({ phase, choices, selected, floors, startGuess, marks, lastPos }) {
    const [x, y, z] = phase === 'here' ? startGuess : phase === 'point' ? marks[0].model : lastPos ?? marks[1].model;
    this.from = { x, y, z };
    this.choices = choices;
    this.selected = selected;
    this.floors = floors;
    this.phase = phase;
    $('ar-pick-title').textContent = {
      here: 'Where are you standing?', point: 'Choose a second point',
      realign: 'Where should the arrows line up?', check: 'Choose a check point',
    }[phase];
    this.filter.value = '';
    this.filter.hidden = choices.length <= 6;
    this.panel.hidden = false;
    $('ar-card').hidden = true;
    $('ar-place').ariaExpanded = 'true';
    this.render();
    $('ar-cancel').focus({ preventScroll: true });
  }

  close() {
    if (this.panel.hidden) return;
    this.panel.hidden = true;
    $('ar-card').hidden = false;
    $('ar-place').ariaExpanded = 'false';
    $('ar-place').focus({ preventScroll: true });
  }

  render() {
    const matches = searchPois(this.choices, this.filter.value, this.floors, this.from);
    this.list.replaceChildren(...matches.map(({ poi, floor, distance }) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.ariaPressed = String(poi === this.selected);
      const name = document.createElement('strong');
      name.textContent = poi.name;
      const detail = document.createElement('small');
      detail.textContent = this.phase === 'here' ? floor : this.phase === 'point'
        ? `${metres(distance)} from start` : `${metres(distance)} away`;
      button.append(name, detail);
      button.addEventListener('click', () => {
        this.close();
        this.onChoose(poi);
      });
      return button;
    }));
    if (!matches.length) this.list.textContent = 'No matching places. Try a name or number.';
    this.list.scrollTop = 0;
  }
}
