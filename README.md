# EstiSketch Demo Studio (`estisketch-demo-studio`)

Standalone plugin for **EstiSketch** providing hands-free 3-act promo demo choreography and a dedicated floating **Demo Studio** recorder control window.

## Installation

### Install via EstiSketch GUI (Add-on Manager)

1. Build the archive:
   ```bash
   python3 scripts/build_addon.py
   ```
   (produces `dist/estisketch-demo-studio-1.0.0-addon.zip`).
2. In EstiSketch, open **App Menu → Add-on Manager... → Installed Add-ons → Install from Archive / .py...** and select `dist/estisketch-demo-studio-1.0.0-addon.zip`.

### Local development (symlink into EstiSketch user plugins)

```bash
mkdir -p ~/.config/estisketch/plugins
ln -s /home/andrew/Documents/Python_Projects/estisketch-demo-studio/src/estisketch_demo_studio \
  ~/.config/estisketch/plugins/estisketch_demo_studio
```

### Editable pip install (into EstiSketch's Python environment)

```bash
pip install -e .
```

## Usage

- **Floating Demo Studio GUI**: Open **Tools → Demo Studio...** (or press `Ctrl+Alt+D`). Drag the floating control window onto a second monitor or outside your OBS capture crop.
  - **Plan Picker**: Select bundled demo/QA `.esk` plans or browse for any custom `.esk` / `.xml` file.
  - **Transport & Act Jump**: Play / Pause, Restart, Stop, or jump directly to **Act 1 (2D)**, **Act 2 (3D)**, or **Act 3 (.glb)**. Includes a configurable **Start delay** countdown (default `3.0s`, with **Start Now** or **Stop** to cancel) and an optional **Auto-minimize Studio** toggle so single-screen users can clear the Studio window before recording begins.
  - **Live Speed Control**: Drag the speed slider (`0.1×` – `4.0×`) or click quick speed presets while recording. Default pacing (`1.0×`) is tuned for comfortable real-time viewing.
  - **Realistic Object Placement**: Optionally place default walls, doors, windows, rooms, stairs, and fixtures first, then select them and apply target properties/finishes via the Properties Dock.
  - **Per-Act Target Durations & Clean Capture Mode**: Configure target seconds for each act and hide canvas status pills so the recorded window stays spotless.
  - **Keyframes Tab (`Ctrl+Alt+K`)**: Capture 2D/3D/split camera poses, 3D sun/render-style states, and deduplicated floor-plan snapshots as you build and navigate; reorder keyframes, edit transition/hold durations and easing, save/load `.eskdemo.json` sequences, preview smoothly (progressively animating newly added elements), and render deterministically to `.mp4`/`.webm` via FFmpeg.
  - **Built-in Screen Recorder**: On Linux, defaults to **Native (Portal / PipeWire)** using GStreamer for zero-lag compositor capture (remembers window selection; click **Pick Window** to re-select). Also includes **In-App (GTK4 / FFmpeg)** capture across platforms. Supports `Match Window`, 720p, 1080p, 1440p, and 4K at 24/30/60 fps, `.mp4` (H.264) / `.webm` (VP9), quality presets, **Folder...** / **Save As...** output selection, and optional auto-record during demo playback.
  - **Timing Export**: Copy timestamp breakdowns or export recorded/planned timings as `.json`, `.csv`, `.txt` (with YouTube chapters), or `.srt`.
- **CLI Mode**:
  ```bash
  python3 run_dev.py --demo-replay
  python3 run_dev.py --demo-replay qa_test_plans/15_t_shaped_farmhouse_porch.esk --demo-speed 1.0
  ```
- **Keyboard Shortcuts (during demo playback)**:
  - `Space`: Pause / Resume
  - `Up` / `Down`: Step speed (`0.1×` – `4.0×`)
  - `Escape`: Stop / Abort cleanly
