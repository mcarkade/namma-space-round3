"""Real-renderer regressions for geometry outside the current camera view.

Run with the project's CUDA environment:
    python -m unittest pipeline.test_train_visibility -v
"""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import torch

from . import train


@unittest.skipUnless(torch.cuda.is_available(), 'CUDA renderer required')
class TrainingVisibilityTest(unittest.TestCase):
    def test_full_frames_do_not_fade_unseen_geometry(self):
        self.check_unseen_geometry()

    def test_crops_do_not_fade_unseen_geometry(self):
        self.check_unseen_geometry(patch_size=16)

    def test_recomputed_full_frames_do_not_fade_unseen_geometry(self):
        self.check_unseen_geometry(memory_efficient=True)

    def test_empty_camera_view_stays_finite_and_keeps_unseen_geometry(self):
        self.check_unseen_geometry(all_invisible=True)

    def check_unseen_geometry(self, patch_size=0, memory_efficient=False, all_invisible=False):
        torch.manual_seed(42)
        device = torch.device('cuda')
        # Each cluster has close neighbours for scale initialization. The second
        # cluster is outside the camera frustum and receives no image evidence.
        square = np.array([[-.02, -.02, 2], [-.02, .02, 2],
                           [.02, -.02, 2], [.02, .02, 2]], dtype=np.float32)
        xyz = np.concatenate([square, square + [10, 0, 0]]).astype(np.float32)
        if all_invisible:
            xyz[:, 0] += 20
        view = dict(rgb=torch.zeros(32, 32, 3, dtype=torch.uint8), mask=None,
                    K=torch.tensor([[32., 0., 16.], [0., 32., 16.], [0., 0., 1.]]),
                    w2c=torch.eye(4))
        scene = SimpleNamespace(xyz=xyz, rgb=np.zeros((8, 3), dtype=np.uint8),
                                views=[view], train_ids=[0], scale=1., signature='visibility-fixture')
        splats = train.initialize(scene, 8, device)
        _, info = train.render(splats, view, device, 0)
        self.assertEqual(set(info['gaussian_ids'].tolist()), set() if all_invisible else {0, 1, 2, 3})
        unseen = slice(None) if all_invisible else slice(4, None)
        before = splats['opacities'][unseen].detach().sigmoid().clone()
        scratch = Path(__file__).resolve().parents[2] / 'work' / 'scratch'
        scratch.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='visibility-', dir=scratch) as out:
            args = SimpleNamespace(out=Path(out), seed=42, cap_max=8, steps=100, opacity_reg=0.01, grid=True, noise=1.0,
                                   schedule_steps=30000, sh_interval=1000, patch_size=patch_size,
                                   memory_efficient=memory_efficient, log_every=100, checkpoint_every=100)
            train.train(scene, splats, args, device, saved=None)
        after = splats['opacities'][unseen].detach().sigmoid()
        print('unseen opacity before:', before.tolist(), 'after:', after.tolist())
        torch.testing.assert_close(after, before, rtol=0, atol=1e-6,
                                   msg='Full-frame training faded geometry that this camera cannot see')


if __name__ == '__main__':
    unittest.main()
