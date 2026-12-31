# MBTI-Manual-Behavior-Tracking-Interface

MBTI 2.1.0 lets you label behaviors while watching a video or stepping through it frame by frame. Use up to ten keyboard shortcuts, review overlapping behaviors on the timeline and export frame-level labels and durations to CSV.

## Features

- **Time-boxed recording** — Set a limit in minutes and seconds. The shaded timeline shows the recording window. A red marker warns when the limit extends past the end of the video.

- **Keyboard labeling** — Open **Key slots** to assign up to ten behavior keys. The defaults are `1` through `9` and `0`. Multiple behaviors can overlap.

- **Frame review** — Pause and use the **ON/OFF** switches to correct the current frame. Color-coded tracks show when each behavior occurs. Drag the dividers to resize the video, timeline and sidebar.

- **Range editing** — Zoom with the mouse wheel, pan with **Shift + wheel**, and drag with the right mouse button to add or clear labels. Use **Set In**, **Set Out** and **Play range** to review a selection. **Erase labels** can clear selected behaviors over a range or the entire video.

- **Undo and redo** — Undo up to 20 edits with **Ctrl + Z** and redo with **Ctrl + Y**.

- **CSV import and export** — Review per-frame labels and totals before saving. The interface and CSV use the same labeled frame counts and video frame rate. When a CSV already exists, you can overwrite it or save a separate copy.

- **Session recovery** — MBTI reopens the previous session when its files are available. While you have unsaved edits, MBTI saves a temporary recovery copy every minute. After an unexpected exit, choose **Recover**, **Later** or **Discard copy**. Use **Export CSV** to save the final result.

### **Basic UI**

<img width="1600" height="960" alt="MBTI 2.1.0 with a searchable video list and color-coded behavior tracks" src="docs/images/basic-ui.png" />

| Right panel | What you can do |
| --- | --- |
| **Video files** | Click **Open folder** and search by filename. Double-click a video or press **Enter** in the search box to load the selected match. |
| **Behavior recording** | This tab opens when you load a video. Enter comma-separated behavior names and click **Set** to start a new label set, or use **Import CSV** to continue existing work. |
| **Bookmarks** | Click **Add** to save the current position. Double-click a saved frame to jump back to it. |

Switching tabs keeps your search and video selection. While recording, the recording tab stays open. Click **Stop recording** to return to the other tabs.

### **Behavior Recording**

<img width="1600" height="960" alt="Interval mode with a pending Sniffing label from frame 750 through frame 925" src="docs/images/behavior-recording.png" />

Choose **Live** or **Interval** and check the key assignments in **Key slots**. Start with **Add labels** to keep earlier annotations. Set the limit and click **Record labels**. Press **Space** to play or pause.

To record a specific range, right-drag across the timeline and choose **Start recording**. You can also right-click a range selected with **Set In** and **Set Out**. MBTI pauses at the first selected frame so you can hold a behavior key before pressing **Space**. Both endpoints are included. The selection sets the bounds for this session and leaves your usual **Limit** unchanged.

| Mode | How to label | When playback reaches the limit |
| --- | --- | --- |
| **Live** | Hold the behavior key while the video plays. Release it when the behavior ends. | Playback stops and recording ends. |
| **Interval** | Hold a behavior key and move with **←**, **→** or playback. Release the behavior key to label both endpoints and all frames between them. Press **Esc** to cancel a pending interval. | Playback stops. Recording stays active for further edits. |

In **Interval**, keep holding **→** to scan forward. Press and release a behavior key each time the behavior occurs. Scanning continues until you release the arrow or reach the boundary. You can also work backward with **←**. In either mode, arrow keys stay inside the recording window.

- **Add labels** keeps existing labels when you replay a section.
- **Overwrite labels** replaces assigned behaviors on frames played in Live or inside an interval confirmed on release. Stopping early preserves the remaining frames. In Live, replaying a section in Overwrite can replace labels you just recorded.
- **Shift + behavior key** erases just that behavior in either mode. For example, if **1** means Walking, **Shift + 1** erases Walking. Release the behavior key to finish. Shift and shifted symbols such as **!** are reserved. For repeated erasing in Add, enable **Erase mode**.

With **Show overlay** enabled, each held key appears beside its behavior name in the top-left corner of the video. The key color matches the behavior track even after you reassign a shortcut. A red **ERASE** tag or a compact minus sign indicates deletion. In this example, **Shift + 3** erases Rearing while the other behaviors are being labeled.

<img width="600" height="94" alt="Ten held behavior keys with a red ERASE indicator on Rearing" src="docs/images/key-overlay.png" />

### **Data Preview**

<img width="1000" height="700" alt="Behavior totals in time and frames with active labels highlighted" src="docs/images/data-preview.png" />

### **Exported CSV**

<img width="862" height="656" alt="Example CSV with video metadata, totals and binary labels for each frame" src="docs/images/exported-csv.png" />

Each frame has one row, starting at frame 0. A value of **1** means the behavior is present and **0** means it is absent. The example shows the first 19 frames from the session above.

**Reading the times** — The playhead shows the start time of the current frame. **Session** measures the current recording span. To check a behavior's duration, compare its **CSV total** with **Total seconds** in the export. MBTI divides the number of labeled frames by the video frame rate and rounds to the nearest millisecond. For example, frames 45 through 95 include 51 frames, or 1.700 seconds at 30 fps.

**Older AVI files** — When an AVI contains gaps, MBTI can convert older image-based labels to timeline frames. This includes the time each image stayed visible. The resulting durations may change. Use **Save As** to preserve the original CSV. New exports include a `Frame basis,Timeline` row for these videos.

**Known display issue in 2.1.0** — In Live with Overwrite enabled, stopping immediately after a Shift erase can leave another behavior's sidebar total one frame behind. Check **Preview** or reopen the exported CSV to verify the total.

## Update Log

### 26.12.31.
MBTI 2.1.0

**Highlights**
* **Three sidebar tabs** — Search the full video list, review labels and jump to bookmarks without losing your file selection.
* **Record a selection** — Right-click a timeline selection and choose **Start recording** to use exact frame boundaries.
* **Live and Interval** — Label during playback or mark a span while stepping through frames in either direction.
* **Ten key slots** — Assign shortcuts and use Shift with any behavior key to erase that behavior.
* **Timeline editing** — Review tracks, edit ranges, set a limit in seconds and undo recent changes.
* **Safer saves** — Resume previous work, recover unsaved labels and choose where to export CSV files.

### 25.09.03.
MBTI 2.0.0 released!

**Highlights**
* **Smooth, reliable playback** — Snappy scrubbing and stable frame-accurate stepping for stress-free review.
* **Easy key setup** — Map your preferred keys to behaviors in seconds. No hardcoded shortcuts.
* **Clean UI** — Focused layout with overlays that stay readable while you work.
* **Simple data export** — One click to export per-frame labels and totals to CSV.
* **Resume existing work** — Import prior datasets and continue labeling without losing progress.


### 24.08.21.
MBTI 1.1.1 released
- able to export behavior data in *.csv

### 24.08.02.
MBTI 1.0.0 released
- able to track two behaviors at the same time for a specified minutes.

## Requirements

For the Python version, install Python 3.10, PyQt5 and OpenCV. Keep these four files together in the same folder.

| File | Purpose |
| --- | --- |
| [`MBTI.py`](MBTI.py) | Starts the app and handles playback, recording, editing and CSV input and output. |
| [`mbti_player.py`](mbti_player.py) | Provides the timeline, behavior overlays, layout controls and visual styles. |
| [`mbti_recovery.py`](mbti_recovery.py) | Saves temporary recovery copies and reads them after an interrupted session. |
| [`mbti_version.py`](mbti_version.py) | Sets the version shown in the app and the Windows file properties. |

The Windows package includes Python and the required modules. Keep the `_internal` folder beside the executable.

## Installation
### Option A — Run from source (Conda, Fast Execution)
Install Anaconda or Miniconda first.

1. Download and extract the repository or clone it with Git.

```bash
git clone https://github.com/coldlabkaist/MBTI-Manual-Behavior-Tracking-Interface.git
cd MBTI-Manual-Behavior-Tracking-Interface
```

2. Open a terminal in the project folder and create the environment.

```bash
conda create -n mbti python=3.10 pip -y
conda activate mbti
pip install PyQt5==5.15.11 opencv-python==4.12.0.88
```

3. Activate the environment and run MBTI.

```bash
conda activate mbti
python MBTI.py
```

### Option B — Run the prebuilt app (Windows, Easy Installation)

1. For the three-tab interface, obtain `MBTI_window_executable_2.1.0_tabs.zip` from the distributor. The [previous Windows download](https://drive.google.com/file/d/1GYmbJBYuUgZxJvPzaPTN7LokJ2U0z5VZ/view?usp=sharing) may contain an earlier version.

2. Extract the entire ZIP. Keep the `_internal` folder beside the executable.

3. Open `MBTI-2.1.0.exe`.

### Build the Windows package

To build the executable yourself, keep [`MBTI.spec`](MBTI.spec) with the four Python files and run these commands in the activated environment.

```bash
python -m pip install pyinstaller==6.15.0
python -m PyInstaller MBTI.spec
```

The output folder is `dist/MBTI-2.1.0`.

---

Developed by YJ

MBTI is provided for research and academic purposes.

Copyright (c) 2024, coldlabkaist
