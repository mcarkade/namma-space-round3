# Copyright 2024 Yuehao Wang (https://github.com/yuehaowang).
# Adapted from gsplat examples/lib_bilagrid.py, Bilateral Guided Radiance Field
# Processing (https://bilarfpro.github.io/). Modifications: single-view slicing,
# crop coordinates, and sampled-view TV; omitted CP4D and optional dependencies.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy at http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND. See the License for permissions and limitations.
"""Pure torch per-image bilateral affine colour grids. Never bake into the PLY."""

import torch
from torch import nn
from torch.nn import functional as F


class BilateralGrid(nn.Module):
    """Identity-initialized 16 x 16 x 8 grids with twelve affine coefficients."""

    def __init__(self, num_images, width=16, height=16, depth=8):
        super().__init__()
        identity = torch.eye(3, 4).reshape(1, 12, 1, 1, 1)
        self.grids = nn.Parameter(identity.repeat(num_images, 1, depth, height, width))
        self.register_buffer("luma", torch.tensor([0.299, 0.587, 0.114]))

    def forward(self, rgb, index, xy):
        """Transform HWC RGB using full-image coordinates xy in [0, 1]."""
        guide = (rgb * self.luma).sum(-1, keepdim=True) * 2 - 1
        coords = torch.cat((xy * 2 - 1, guide), dim=-1)[None, None]
        affine = F.grid_sample(
            self.grids[index:index + 1], coords, mode="bilinear",
            padding_mode="border", align_corners=True,
        )[0, :, 0].permute(1, 2, 0).reshape(*rgb.shape[:2], 3, 4)
        return (affine[..., :3] @ rgb[..., None]).squeeze(-1) + affine[..., 3]

    def tv_loss(self, index):
        """Unbiased sampled-view estimate of the full-grid mean squared TV."""
        grid = self.grids[index:index + 1]
        return sum(grid.diff(dim=dim).square().mean() for dim in (2, 3, 4))
