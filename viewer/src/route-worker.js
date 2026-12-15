import { NavGrid } from './nav.js';
import { Router } from './route.js';

let router;
self.onmessage = ({ data }) => {
  if (data.init) {
    const { meta, heights, options, floors } = data.init;
    router = new Router(new NavGrid(meta, heights, options), floors);
    return;
  }
  try {
    self.postMessage({ id: data.id, result: router.find(data.start, data.target) });
  } catch (error) {
    self.postMessage({ id: data.id, error: error.message });
  }
};
