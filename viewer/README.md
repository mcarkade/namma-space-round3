# Namma Space viewer

Explore a building in a browser with WebGL2. Use WASD and the mouse, the arrow keys, or touch.
The viewer uses three.js and [Spark](https://sparkjs.dev) to render the Gaussian splats.
The static site loads its code and scene from the same host and uses system fonts.

## Run

```
npm ci
node tools/make_test_scene.mjs   # synthetic two-floor house -> public/scenes/test-house/
npm run dev                      # http://127.0.0.1:5173/
npm test                         # navigation and movement tests (node --test)
npm run build                    # static site in dist/ (base './', works from any sub-path)
npm run preview
```

URL options: `?scene=<id>` (default: first entry of `public/scenes/index.json`),
`?debug=1` (FPS, frame time, position, layer), `?lock=0` (drag look without mouse capture),
`?lod=0` (disable Spark LoD), `?power=low` (ask the browser for the integrated GPU),
`?tour=1` (after Start, play the supplied tour hands-free with place controls hidden).
If no tour file is available, the viewer opens for normal exploration. The default scene
is the synthetic test house. Development can open any local scene with `?scene=<id>`.
Production builds ship the scenes listed in `public/scenes/index.json`.

## Open a finished scene

The launcher assembles the tested app and the selected scene in `output/site/`. Run `bash namma.sh --serve` from the extracted project. Serve that directory alone when deploying. Keep raw video, surveys, reports and draft places outside the visitor site. Test the actual destination link after changing the host.

## Find and label places

- Once a scene has named places, select **Navigation** or press **/** to search by name, alias, category or floor. Use the arrow keys to select a
  result and **Enter** for directions, or choose **Go there** to jump next to it.
- Click or tap any place label or map pin to open its details. With the mouse captured,
  aim at the label and click or press **E**. The card shows its floor and distance. Choose
  **Directions** to walk there or **Go there** to teleport.
- Press **M** for the full map and use the tabs to change floors. Scroll to zoom and drag to pan. An area behind a door, such as the auditorium beyond door 3011, is drawn in place on the same map when both sides of the door have a photo plane (`<pin id>-plane` in `surfaces`); select one of its places for directions through the door. Without the planes, each area gets its own tab.
  Click or tap open floor to set a walking waypoint. The map marks the route endpoint in blue.
  Close the map to follow the blue line.
- The cyan line marks the walking route. The panel shows remaining distance, estimated
  walking time at 1.3 m/s and the next floor change. Routes update when you leave the line.
  **Guide me** or **G** walks the route for you, up and down stairs, at walking pace. Moving, a deliberate look,
  **Stop guide** or **G** takes back control; arriving ends it. The guide only turns the view and walks forward
  through the normal movement rules, aiming at the furthest route point it can reach in a straight line
  (`src/guide.js`). **Clear** or **X** removes the route. **Esc** pauses or resumes and keeps active directions.
  Arrival requires a clear final step, at most 8 cm of height difference on the walking grid and
  a distance of at most 1 m to the closest pin on that floor. If the destination is unreachable,
  the route ends at the closest reachable grid cell.

### Edit places as an operator

Open `?scene=<id>&edit=1`, start the viewer and press **T**. You can also choose **Edit place**
from a search result or a pin. The visitor URL without `edit=1` only reads the served list,
even in the same browser.

1. Choose a floor. Click a walkable spot at the entrance or choose **Add at my feet** where
   you are standing. For **Use crosshair**, aim down at a nearby floor before opening the editor.
   Scroll or pinch to zoom and drag empty space to pan.
2. Enter the name, category and any other search terms. Choose **Save place**, then **Done**
   to start another. To correct a place, select its pin, label or name. Drag the pin or click
   the correct entrance, then save. To move across floors, select the new floor before clicking.
   **Cancel** drops unfinished changes. **Undo** reverses up to 50 actions since the last reload,
   including saves, deletions, imports and dismissals.
3. **Still to place** lists names from `place_names.json` such as `{"floor": 0, "name": "Help desk"}`.
   Select a name to work on its assigned floor. Each placed pin clears one matching entry,
   ignoring case and extra spaces. **Paste names** adds unplaced entries, one per line.
4. In **Doors to check**, select a pin and use **View in 3D** to inspect the entrance.
   Correct the name or location if needed. Tick **I checked the name and doorway** and
   select **Save as checked**. Ordinary saves leave the check open. Changing the name or
   location reopens it. For a suggestion, choose **Review**, then **Save reviewed place**
   or **Cancel**. Use **Dismiss** for a false detection.
5. **Export pois.json** downloads the full list including unplaced names. Resolve missing places
   before handing it over. Keep a backup, replace `scenes/<id>/pois.json` on the served site,
   then reload `?scene=<id>` and check search and directions. Run
   `node tools/check_routes.mjs <scene-folder>` from `viewer/` on the updated folder.

Drafts stay in this browser for each scene. A new walking grid gets a separate draft, even
when the URL is reused. **Import** replaces the draft with a saved
`pois.json`. **Use site list** restores the version loaded when this page opened.
If storage is blocked, export before reloading or closing the tab.

## Optional venue features

The opening floor loads first. The remaining floor models load in the background, nearest first. A jump to an unloaded floor waits for the model. For an unplugged phone walk, load a plain scene URL without a destination and wait for **Ready to explore**. This improves startup time but still uses memory for every floor.

Add these fields only to surveyed entries in the **served** `pois.json`. Edit the pins first, preserve a copy and confirm the result from a clean profile.

An optional `"arMark": {"position": [2.4, 0, 6.5], "hint": "Aim at the centre of the metal sill."}`
identifies a fixed floor point a visitor can mark with the camera. Keep the routing pin on clear ground.
When a floor has two such points at least 3 m apart, AR uses those points for alignment and checks.
Each point must be within 2 m horizontally and 20 cm vertically of its pin. Check the pairing again
after moving a pin. Walk to each mark and aim from within 2.5 m. Use another point to measure drift.

`labelPosition` is an optional world point `[x, y, z]` for the visible label. A label on a step,
armrest or door can sit above the feature while the route ends beside it. Keep it within 2 m
horizontally and 0–3 m above the standing point. The default is a nearby wall at sign height.
Guide me turns to that label on arrival. At a viewpoint such as a balcony or a landing, set
`arrivalLookAt` to a world point `[x, y, z]` in the intended view. **Go there** then puts the
visitor on the marked spot and faces that point. **Guide me** also turns to face it on
arrival. A doorway keeps its own entry direction when crossing between scenes.

| Feature | Data and behaviour |
|---|---|
| Place photo | Add `"photo":"east-door.webp"` and copy the approved image into the scene's `photos/` folder. Use a plain filename containing letters, digits, hyphens or underscores plus .jpg, .jpeg, .png or .webp. |
| QR code | On a hosted HTTPS domain, open a published pin and choose **QR code**. The viewer generates the link on the device. It opens directions from the entrance. The control stays hidden on localhost, raw IPs and unpublished pins. |
| Lift | Add the same `"lift":"east"` to the exact waiting point on each floor served by that lift, once per floor. Select **Via lift** for another floor. The viewer checks both walking legs and waits for confirmation at the lift. In AR, exit the session there, continue from the other floor and align again. This does not certify an accessible route. |
| Another wing | List each complete scene in `scenes/index.json`. On the exit pin add `"connection":{"scene":"east","entry":"west-gate","name":"East wing","poi":"reception"}`. Use published IDs. After walking to the exit, confirm the transition at the real entrance. The other scene starts at that entrance and routes to the optional goal. Add a separate return link if verified. |

Run `node tools/check_routes.mjs <scene-folder>` for each scene, including the destination scene. A lift or linked exit is a handoff. No walking segment is drawn through an unobserved gap. For a plan comparison of separate wings use `python pipeline/site_map.py --help` from the repository root.

### Connect two views of the same door

For separately captured rooms, verify which door opens in both views. Add a pin on clear floor on each side. Set each pin’s `entryYaw` in radians to face away from the door, into that pin’s own scene. To face a visible point, use `Math.atan2(pinX - pointX, pinZ - pointZ)`. Use the exact foot height on each grid. Never copy coordinates from one room into another.

For example, a lobby pin named **Gallery entrance** with ID `gallery-door` and a gallery pin named **Gallery exit** with ID `lobby-door` use these respective `connection` objects.

```json
{"scene":"gallery","entry":"lobby-door","name":"Gallery","action":"Enter gallery"}
```

```json
{"scene":"lobby","entry":"gallery-door","name":"Lobby","action":"Exit gallery"}
```

Publish both scenes in `scenes/index.json` and test both directions from the visitor URL. The `action` enables search one door away. Choose **Directions** to walk to the correct door. The distance shown is for that leg. Confirm the crossing to open the next view facing into the room, with directions to the selected place. While exploring freely, face the door within one metre and select the action or press **E**. On a phone, exit AR before crossing and align again on the other side.

Closing the doorway prompt keeps your destination. Select the door again or press **E** there to continue. Away from a door, **E** opens details for the place you aim at. Choose **Cancel directions**, press **X** while walking or start a different route to clear that destination.

After Start, the viewer can preload one model in the background for a nearby door or the active route. It keeps the file compressed until you cross. This requires HTTPS or localhost, browser cache access and a server validator (ETag or Last-Modified). Files above 100 MB, Save Data and slow connections skip preloading. Add `&preload=0` to disable it. The next view still needs time to decode and draw.

## Trace a floor plan

Open `http://127.0.0.1:5173/plan.html` while the local viewer is running. The editor
works without internet and keeps the draft and its images in the current browser.
Add each floor using its survey code, choose a plan photo or screenshot, then mark
both ends of a measured distance to set the scale. Trace the walkable areas and
mark stairs, lifts and any taped markers. Paste the place names once, then select
each name and click its door on the correct floor.

**Download plan.json** saves the marks. Put the source images alongside it with the
filenames shown in the editor. **Open plan** restores the marks and asks for any
images the browser needs. Once a scene has a fitted plan image, its map shows the
**Show floor plan** switch. **Edit places** lists any placements flagged for review.

## Checking scale in the editor

On one floor, select **Measure**, zoom in and choose two landmarks you measured on site. The map shows their straight horizontal separation. Use a long, level span to reduce the effect of a small placement error. Repeat the measurement before drawing conclusions. Select **Done** to return to placing doors. This tool leaves pins and scale unchanged.

## AR directions (Android Chrome)

The directions panel shows **Walk with AR** on phones that support WebXR AR, such as Chrome on an ARCore phone.
The scene needs two named places at least 3 m apart on the same floor for alignment.
It opens the camera and draws the route as chevrons on the real floor, a few metres ahead.

1. Choose **Directions** to your destination, then **Walk with AR**. **You are at** suggests the location
   in the 3D view. Tap **Change** if you are elsewhere. Select your actual place and floor, stand at that spot,
   aim at the floor by your feet and tap **I'm here** once tracking starts. The first mark uses a floor
   hit within 1 m of your feet when available. Otherwise it uses the phone’s tracked position and assumes
   you’re holding it 1.4 m above that spot.
2. Under **Point at**, choose a second named spot on the same level, ideally about 6 m from the start.
   Stop near it. If you see four corners, sweep slowly across a tile seam. **Mark** stays visible but
   disabled until the camera finds a suitable surface. Centre the white ring on the exact floor point and tap
   **Mark**. A height mismatch over 40 cm blocks the mark. A spacing mismatch over 12% keeps your first
   point so you can retry the second. Use **Start over** if the first was wrong.
3. Walk. The card shows the floor, the next turn or stairs, the distance and the walking time. The route is
   planned again when you are more than 1.2 m off it. When the route is out of view, a hint at the top says
   whether it is to your left, to your right or behind you. Face the route to see the next turn. If drift puts the phone inside a wall on the map,
   the route starts from a walkable spot within 1 m. If tracking pauses, stop walking. Keep a door frame
   in view and move the phone slowly from side to side. Directions hide until tracking returns. If the
   phone resets its coordinate system, repeat both marks. At a doorway between separately mapped spaces,
   exit AR before crossing and align again in the next space.
   Arrival requires a clear last step within 1 m on the destination floor.
   For nearby doors, the phone compares distances to the pins using your position before the map adjustment.
4. **Check** suggests the nearest independent place on this floor. Confirm the name and aim at its exact floor point.
   **Mark** shows the horizontal offset for 12 seconds without changing alignment. Record it before correcting.
   Over 50 cm, check the mark again or realign.
5. **Realign** corrects a shift. Mark a known floor point on your current level. **Back** cancels a check or correction.
   If the heading is wrong or the mark height is off by more than 40 cm, use **Realign** then **Start over**
   to repeat both marks.
   **Exit AR** returns to the 3D view.

The two marks fix the turn and shift between the phone's tracking and the model; the scale is the model's own
(from the tape). Code: `src/ar.js` (session and overlay), `src/ar-places.js` (which places to suggest),
`src/ar-math.js` (alignment), `src/path.js` (cues).

`node tools/ar_check.mjs http://127.0.0.1:5173/ --headless` checks the flow in desktop Chrome
with simulated tracking against the dev server.
The real WebXR session also runs on an Android 13 x86_64 emulator with ARCore, Emulator 35.6.11 and the
Chromium 144 x64 snapshot (Graphite off); the virtual room is small, so use two places about 3 m apart
(Welcome Room and Central Corridor in the test house). The final test needs a phone.

Run `node tools/check_routes.mjs public/scenes/<id>` after exporting the scene's
`pois.json`. It tests all ordered pairs of placed destinations and checks body
clearance along each route against the walkable grid. The JSON report includes the first failed
sample on each blocked route. When available, `examples.detours` gives one route per floor
where a straight walk fails, and `examples.crossFloor` gives the shortest passing route between
floors. Walk these examples in the viewer to check the grid against visible rooms and obstacles.

## Scene contract

`public/scenes/index.json` is `[{"id": "...", "name": "..."}]`. A scene is the folder
`public/scenes/<id>/` containing:

- `manifest.json`: `name`, `splat` (`.spz` or `.ply`), `eyeHeight`, `spawn {position (feet), yaw}`, `floors [{name,y}]`,
  `nav {file, origin [x0,z0], cell, width, depth, layers}`, `bounds`.
  To align a trained model with a corrected survey, the viewer applies `splatScale` (positive number),
  then `splatQuaternion [x,y,z,w]` and `splatPosition [x,y,z]` to the mesh. These default to an identity
  transform. Generate the walkable grid, places, spawn and camera path in the corrected coordinates.
  The optional `background` colour (`#RRGGBB`) shows through transparent areas. Choose it against
  the original footage. `verticalFov` sets the vertical field of view in degrees. `showWalkway: false`
  starts the walkable-floor tint off instead of showing it while the visitor moves. Visitors switch it
  between while moving, always and off (menu: **Walkable floor**, or **V**) and hold **B** to see it at any time. Directions still show when requested.
  Optional `surfaces` hold photographs projected onto measured flat areas such as a stair tread.
  Each entry has a local `texture` filename (JPEG, PNG or WebP), four world-space `corners` and
  matching `uv` pairs. List corners in reading order as seen from the room. The triangles use
  indices 0, 2, 1 and 1, 2, 3. These surfaces affect visibility only. Check them from both ends
  of the walk, especially next to seats and door frames. A missing image leaves the splats visible.
  Optional `storeySplats ["storey1.spz", "storey2.spz", ...]`, one per entry of `floors`, each
  trained on that storey in the shared frame: the viewer then loads these instead of `splat` and
  shows the walker's storey. The floor changes only when the feet are within 30% of the floor
  spacing of another floor's level, so a half-landing does not flicker between storeys.
  Optional `notices [{text, floor, position [x, footY, z]}]`: signs drawn in the scene, such as
  stairs that lead out of the captured floors. They are not places: not searchable, not routed to.
- the splat file (keep each file under 100 MB).
- `nav.bin`: Int16 little-endian, no header, index `layer*(D*W) + row*W + col`, value = walkable
  floor height in millimetres (world Y), `-32768` = not walkable. Column runs along +X, row along +Z,
  cell centre `x = x0 + (col+0.5)*cell`, `z = z0 + (row+0.5)*cell`.
- optional `tour.json`: `{step, points: [[x, eyeY, z, yaw, pitch], ...]}`, points `step` metres apart:
  the filmed path. The viewer puts a walker that is boxed in on every side back on its nearest point.
  The light tint that shows the walkable floor while you walk, and fades when you stop, comes from `nav.bin`, not from this path.
- optional `pois.json`: an array of places. IDs are stable and unique within a scene.
  Categories are `room`, `zone`, `item` and `facility`. Position is `[x, footY, z]` in
  metres and `floor` is the zero-based index in the manifest's `floors` array. An
  unplaced entry has both `position` and `floor` set to `null`.
  The editor keeps the original capture fields and plan IDs. For a checked door,
  `door_review` records the name, floor, position and any capture mark the operator checked.
  A saved suggestion keeps its original ID and source in `reviewed_suggestion`.

```json
[
  {
    "id": "reading-room",
    "name": "Reading Room",
    "category": "room",
    "aliases": ["library"],
    "position": [3.15, 3.05, 2.2],
    "floor": 1
  }
]
```

World frame: metres, +Y up, yaw 0 looks toward -Z. A valid `nav` grid is required for walking. Missing or corrupt navigation shows a loading error.

### Movement rules (`src/nav.js`)

Controls: WASD or arrows to move, mouse to look, Shift to walk faster, Esc to pause,
and M for the map. The pause card has Resume and mouse sensitivity. Phones use a left
thumb joystick and right thumb look. Quality adapts automatically.

At the target position every layer is looked up and the walkable height **nearest the current foot
height** is taken, provided it is at most 0.30 m higher or lower. If none qualifies the move is
blocked. The 0.11 m body radius is checked against cell rectangles at the exact foot position. Small
substeps prevent tunnelling, wall contacts remove the blocked motion, and the remaining motion
slides along the wall. Velocity easing starts and stops promptly without resetting on wall contact.

Authoring note for the pipeline: because the nearest surface wins, ground cells **under a staircase**
should be marked not walkable (no headroom), otherwise the player can walk under the stairs instead of
climbing them.

## Layout

```
src/nav.js        pure grid logic (no three.js / DOM), unit-tested
src/route.js      layered A* with walking clearances and line-of-sight smoothing
src/route-worker.js  runs route searches away from the render loop
src/pois.js       per-scene edits, import/export and fuzzy search
src/wayfinding.js  floor ribbons, projected pins and route progress
src/navigation-ui.js  search, POI cards and navigation dialog
src/place-editor.js   operator map, survey names, suggestions and undo
src/map-input.js      shared mouse and touch controls for both maps
src/player.js    look, smoothed velocity, nav movement, critically damped eye height
src/input.js     keyboard, pointer-lock look, touch joystick + drag look
src/minimap.js   per-level offscreen canvas, corner map, large map, walking waypoints
src/scene.js     manifest, nav.bin, byte-progress download, clean errors
src/quality.js   GPU-based automatic quality with frame-time adaptation
src/main.js      renderer, Spark, state machine (loading / menu / playing / paused / map)
tools/make_test_scene.mjs   fixture generator (also self-checks that the stairs are walkable)
tools/e2e.mjs               Playwright run against the fixture (needs the dev server)
```

With Chrome installed and the dev server running, use
`node tools/e2e.mjs http://127.0.0.1:5173/ --headless`. Omit `--headless` for a
visible browser. Playwright is installed with the viewer's development dependencies.
