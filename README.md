# Namma Space

Team mcarkade · IIT Bombay Techfest 2026

Find a room by name, see the entrance in 3D and follow a route between floors. The viewer renders Gaussian splats for appearance. It uses a separate map of walkable surfaces for step heights, collisions and directions. The same route can guide a visitor in the browser or in WebXR on a supported phone.

The [capture SOP](https://github.com/mcarkade/namma-space-round3/blob/round3/team/print/round3-sop.pdf) covers fieldwork. The [technical abstract](https://github.com/mcarkade/namma-space-round3/blob/round3/team/print/round3-abstract.pdf) explains the design and evidence. The [runbook](https://github.com/mcarkade/namma-space-round3/blob/round3/team/print/round3-runbook.pdf) covers preparation, checks and the live demonstration. The processing ZIP is separate and contains no recordings.

## Run a prepared ZIP

Use Linux or WSL2, Bash, Python 3, an NVIDIA GPU with compute capability 7.5 or newer and a CUDA 12.8 compatible driver (570 or newer recommended). Allow at least 40 GB of working space beyond the inputs and image. Check the actual free space on the host. Use either of these runtimes.

- Apptainer or Singularity with a prepared image. Set `NAMMA_SIF` to its absolute path or put `namma.sif` beside `namma.sh`.
- Docker with NVIDIA Container Toolkit and the tested `namma-space` image. An existing tag takes precedence over an archive. Verify its ID before using it. A clean host can load `namma-image.tar.gz` beside `namma.sh`.

The ZIP includes the built viewer, dependency lists and container recipes. A first image build needs network access, privileges and extra time. Use a prebuilt image for an offline run.

Run the supplied launcher in a directory that contains `venue.zip` and `run_zip.sh`. Pick a new destination.

```bash
bash run_zip.sh venue.zip build --id venue --name "Venue"
cd build/namma_space
bash namma.sh --serve
```

Open [the viewer](http://localhost:8080/?scene=venue) on this laptop. The server listens on localhost. If the ZIP is already extracted, run `bash namma.sh --id venue --name "Venue"` there. Repeat that same command in the same folder to resume. Each successful build keeps the previous site in `output/site.previous`. Back up edited pins separately.

## Prepare phone footage

Start in the source root or an extracted `namma_space` folder. Use Python 3.10 or newer. The guided import uses the standard library. The full decode check needs FFmpeg, NumPy and OpenCV. Copy ordinary camera clips directly into `incoming/` with their original names. Keep another copy of the originals.

```bash
python pipeline/ingest.py incoming --field field --guide
python pipeline/takecheck.py field/videos --stock --decode
bash namma.sh field/videos field/measurements.json --check --id visit
python setup/prepare_venue.py code.zip field venue.zip
```

Put the clean `code.zip` beside the scripts or pass its actual path. Use a fresh field folder when the selection changes. The guide asks for each floor (`0` ground, `1` first, `B1` basement), both ends of a staircase (`0 1` up, `1 0` down), and `skip` for a rejected clip. Use `0 1 B` and `1 0 B` for a second staircase. Add a note after a comma. The guide generates working names, verifies the copies and records measurements and official names. Repeat the command to review saved answers. For spreadsheet entry omit `--guide`, fill `field/walk.csv`, repeat and fill `field/measurements.json`.

Run the quick map on the GPU while a return to the site is possible. Check each floor and the joined stairs. Use a new ID for each batch. Review missing times and any bent corridor. Refilm gaps with overlap before packing. A quick map uses fewer details and can miss frames that the full build places.

### Input

- Working videos use names such as `R01_GF_Walk.mp4`, `R02_StairsA_GF-FF.mp4` and `R03_StairsA_FF-GF.mp4`. Codes ascend from B2, B1, GF, FF, SF and TF to 4F and higher. Film the corridor on each floor a staircase joins.
- For a video spanning several floors type `multi` in the guide. Enter each section and its elapsed start time in seconds or `m:ss`. Type `back` to correct the previous answer. Press Enter when there are no more changes. The first section starts at zero. The guide produces a `<stem>_sections.csv` next to the original in `field/videos/`. Use the header `start_s,take` and one row per section, for example `0,R01_FF_Walk`, `80,R02_StairsA_FF-SF`, `130,R03_SF_Walk`. Use the real times. The last section runs to the end. If preparing by hand, use this same layout. Keep matching pose, metadata or mark files if using instrumented captures.
- The survey names the floors and lists destinations by floor. Taped lens height sets single-floor scale. For connected floors the mean riser height times the number of rises sets their vertical separation. Enter flight counts from bottom to top. The template is under `team/` in source and `input/` in the ZIP.
- The launcher reads `input/plan/plan.json` when packed. An optional traced plan or `--detect-places` produces suggestions. Place entrances by hand if suggestions are absent or wrong. These steps do not require retraining.

## Build behaviour

- Masking is off unless the operator answers yes, sets `"people_present": true` or passes `--people`. The CLI option `--no-people` overrides the survey. If masks fail, the build continues and records a warning. Review people and private material before sharing.
- The full build checks that it placed at least 95% of frames overall and 90% of each clip or timed section. A long room walk cannot hide a missing passage in a shorter clip. Check `frames_by_take` in the report and review the doorway on the map.
- The launcher allows three mapping attempts in total. Missing floors, lost footage, inconsistent scale, a jumping path or doubled stairs can trigger a fresh match. It stops at the first clean map. If every attempt has issues it keeps the best usable scaled map and reports its limits. A failed floor with no exported model gets one lighter training retry. A missing scale, unusable geometry or unavailable GPU can still stop processing.
- `--map-tries 2` permits two attempts in total. With a known cutoff, pass `--budget-minutes` followed by the processing time remaining. Before retrying a usable map, the runner allows for the observed mapping time, 40 minutes per floor and 10 minutes for export. This planning estimate excludes setup, queueing and unexpected delays. It never kills an active stage. Allow extra time for review.
- Read the final warnings and `output/work/venue/report.json`. Check the selected attempt, placement, floor heights, stair joins, masking and walking coverage. If the map jumps, compare the listed clip times with the actual turn. The walkthrough skips gaps over one metre. Even 100% reachability can hide a misplaced corridor.
- A saved site still needs review. See `output/namma.log` for the full run. Use `NAMMA_STRICT=1` only for tests. Use `--redo frames` for changed files that retain the same size and date.

## Review entrances and release

Open [the local editor](http://localhost:8080/?scene=venue&edit=1), press **Start** and **T**. Pick a floor and the walkable side of the correct door. Save a name, category and aliases. Review every required place, then **Export pois.json**. Replace `output/site/scenes/venue/pois.json` with that export. Reopen the ordinary visitor URL in a fresh browser. Drafts live in the editor browser only.

In **Edit places**, select **Measure** and zoom in. Click both ends of a known horizontal span. Compare the distance on the map with your tape reading. This checks scale without changing the map or any places. Select **Done** to resume editing.

Keep a copy of the reviewed file outside the build. A rebuild keeps the last served site in `output/site.previous`. When the walkable map changes, the pipeline moves its previous pins and plan fit into `output/work/venue/previous-places-*`. Check the new entrances before reusing coordinates.

Run the following with Python and Node 22.12+ in the extracted folder.

```bash
python pipeline/acceptance.py output/site/scenes/venue --run output/work/venue > acceptance.json
```

Review every problem. Walk a detour, the closest pair of doors and each flight in both directions. Test AR on a supported phone using a secure origin, two known places and a third independent check. For controls, QR codes, lifts and other buildings see [the viewer guide](viewer/README.md).

## Build from source

Use Node 22.12+ and Python 3.10+. Generate the synthetic test house in a clean checkout before testing. Use your own short capture for a full GPU rehearsal. For that run add `--steps 7000` to the launcher, then inspect the exported files and report.

```bash
cd viewer
npm ci
npm run scene:test
npm test
npm run build
cd ..
bash setup/make_handover.sh ../code.zip
cp setup/run_zip.sh ../
```

The packer reads the committed revision. Use `--working-tree` for local rehearsals. Only use `--image PATH` when distribution is cleared. See [component terms and open release questions](docs/licences.md).

## Credits

Built on open-source software. We thank the authors.

| Project | Use | Licence |
|---|---|---|
| [COLMAP](https://colmap.github.io) | camera poses and sparse reconstruction | BSD-3-Clause |
| [gsplat](https://github.com/nerfstudio-project/gsplat) | Gaussian-splat rasterisation and MCMC strategy; `train.py` and `bilagrid.py` adapt its examples | Apache-2.0 |
| [Spark](https://sparkjs.dev) | splat rendering in the browser and SPZ encoding | MIT |
| [three.js](https://threejs.org) | WebGL scene graph | MIT |
| [PyTorch](https://pytorch.org), NumPy, SciPy, OpenCV, pycolmap, torchmetrics | training and processing | BSD / Apache / MIT |
| [FFmpeg](https://ffmpeg.org) | video decoding | GPL (Ubuntu build) |

Every tool with its version and licence: `docs/licences.md`.

Methods: 3D Gaussian Splatting (Kerbl et al., SIGGRAPH 2023); 3DGS as MCMC (Kheradmand et al., NeurIPS 2024); bilateral grids for appearance (Wang et al., 2024); the Crété-Roffet no-reference blur metric (2007). All scenes are from our own captures.
