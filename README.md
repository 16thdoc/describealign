# describealign

`describealign` is a desktop-friendly Python tool with an accessible GUI for lining up a video with a matching audio file, usually an audio description track, and exporting a synced result without making you hand-edit timestamps like a cave goblin.

It compares the source video's audio against the external audio, figures out where they line up, then builds a usable output file and alignment report. The usual use case is taking a movie or episode plus a separate audio description track and producing a version that is actually watchable instead of spiritually hostile.

![describealign](describealign.png)

## What It Does

- Aligns a video file to a matching external audio track.
- Handles timing drift, offsets, and skipped segments.
- Exports combined media into `videos_with_ad`.
- Writes alignment plots and text reports into `alignment_plots`.
- Supports single files, batch folders, drag-and-drop, and CLI usage.
- Uses an English source-audio track when one is present in a multilingual video, otherwise falls back to its first audio track.
- Can also align audio-to-audio when `--stretch_audio` is used.

This fork also includes a practical quality-of-life change:

- It can preserve the original video audio and add the audio description as an additional audio track instead of always replacing the original.
- Both normal and `--stretch_audio` video output preserve the original streams first and append one `Audio Description` track. Stretch mode encodes only the synthesized/stretched AD audio; copied original audio retains its language/title metadata and is not marked as description. A video with no original audio is supported too.

That makes it much nicer for real-world media workflows where you want both the source audio and the AD track available instead of flattening everything into one irreversible blob.

## Why This Exists

Audio description tracks in the wild are often:

- offset from the video
- extracted from podcasts or alt releases
- padded with intros or junk
- stretched or cut in weird places
- close enough to be useful, but annoying enough to be a pain

`describealign` exists to take that mess, detect the matching structure, and produce something synchronized without you manually scrubbing waveforms for an hour and questioning your life choices.

## Quick Start

### GUI

Launch the app, pick:

- a video file or folder of videos
- a matching audio file or folder of audio files

Then click `Combine`.

The output goes to:

- `videos_with_ad` for the exported media
- `alignment_plots` for the visual and text alignment reports

The GUI supports:

- file picking
- folder batching
- drag and drop
- light/dark theme support based on your OS

### Command Line

Run on one video and one audio file:

```bash
describealign video.mp4 audio_description.mp3
```

Run directly from source:

```bash
python describealign.py video.mp4 audio_description.mp3
```

## Installation

### Option 1: Install From PyPI

Python 3.8+ is required.

```bash
pip install describealign
```

Then start the GUI with:

```bash
describealign
```

### Option 2: Run From Source

Clone the repo and install dependencies:

```bash
pip install -r requirements.txt
python describealign.py
```

### Option 3: Use a Release Binary

Prebuilt releases are available here:

<https://github.com/julbean/describealign/releases/latest>

On macOS, you may need to right-click the app and choose `Open` the first time because Apple insists on being Apple.

## Typical Workflow

1. Grab your video.
2. Grab the matching audio description track.
3. Run `describealign`.
4. Review the output media.
5. Check the alignment plot if you want to verify offsets, skips, or drift.

This is especially useful when the AD track:

- starts late
- starts early
- contains intros or dead air
- was sourced from a different release
- has small timing jumps throughout

## Output Behavior

By default, `describealign` stretches the video timeline to match the audio description timing.

Depending on the mode, it can:

- replace aligned sections of the original audio
- preserve the original audio and add AD as a separate track
- generate a plot and text summary of what changed

The text report includes things like:

- similarity score
- start offset
- rate-change segments
- version and script hash used to generate the alignment

So if the result looks cursed, you have something better than vibes to debug with.

On Windows, large timestamp corrections are loaded from temporary bitstream-filter
files instead of exceeding the process command-line limit. This fallback requires
FFmpeg 7 or newer (the current bundled static FFmpeg satisfies this). It preserves
the same video/original-audio/subtitle corrections; the added AD track is unchanged.
Filter files are removed after FFmpeg exits, including on launch or mux failure.
Alignment reports retain the inline command, not expired temporary paths.

The CLI exits with status `1` if any input pair fails, after attempting the remaining
pairs, and `0` when all pairs succeed. Python callers receive the same status from
`combine()`. Missing/empty or mismatched inputs raise an error rather than reporting
a successful empty batch.

## Advanced Usage

### Batch Processing

You can pass directories instead of single files. Files are matched in lexicographic order.

That means:

- video folder item 1 is paired with audio folder item 1
- video folder item 2 is paired with audio folder item 2
- and so on

This is fast and convenient, but it also means garbage naming leads to garbage pairing, which is fair.

### `--stretch_audio`

`--stretch_audio` flips the alignment direction.

Instead of changing the video timing to fit the external audio, it stretches the audio to fit the video. In this mode, the tool can preserve the original audio and attach the AD track as an additional audio stream, which is often the better output for archive or player-friendly workflows.

It is also required when aligning audio to another audio file.

For automated delivery, pass `--validation_manifest <new-json-path>` with
`--stretch_audio` for one video and one AD input. This mode copies the movie
streams and makes a new stereo AD track. It uses soundtrack from the movie
outside the aligned overlap and fades briefly into the original audio at the
credits. A consistent offset is handled with a trim or delay.

The UTF-8 JSON sidecar identifies the inputs and freshly rendered output, records
the measured replacement and restoration spans, and reports sync measurements
from decoded AD samples and original stream and chapter preservation checks.
Require `schema: 1`, `verdict: "qualified"`, and passing
`metrics.post_render_sync` and `metrics.original_stream_preservation` before
unattended delivery.
`review_required` identifies uncertain coverage, discontinuities, or inconclusive
measurements. The file is written after the render even when it requires review,
so callers must check the verdict independently of the exit status. Narration
completeness and sound quality require a listening review.

#### Replacing existing description

Use `--replace_ad` with `--stretch_audio --validation_manifest <new-json-path>`
and a new output location. The video must have one audio track identified by
the title or handler name `Audio Description`, or by a description disposition,
and a separate soundtrack. The old description is excluded from alignment
and from the stream copy. The remaining streams keep their order and the
replacement is appended last. The source file stays untouched.

The manifest records the removed stream index and the zero-based reference
audio ordinal. Missing or ambiguous descriptions, a missing reference or
failed stream or chapter preservation prevent a verified replacement.
Always check the exit status and the verdict before delivery.

#### Adaptive timing during alignment

With `--stretch_audio` and `--validation_manifest`, the aligner samples shared
sound every 15 seconds inside continuous matches of at least 25 seconds. Weak
matches and offsets of 40 ms or more trigger checks every 5 seconds nearby.
An isolated mismatch cannot change the timing.

A local adjustment needs three consecutive strong offsets beyond the 81 ms
tolerance in the same direction, with stable matches on both sides. The
adjustment is limited to 200 ms and can change by at most 60 ms per five
seconds. The original endpoints and gaps stay in place. At least two separate
windows between the probes must improve by 40 ms or more and pass the sync
check. The strongest of those checks must also pass on the encoded track.

`metrics.adaptive_alignment` records probe counts, outliers, timing changes,
independent checks and unresolved ranges. Sustained drift that cannot be safely
corrected triggers `adaptive_drift_unresolved`. A failed confirmation on the
rendered track triggers `adaptive_render_unverified`. Coverage, edit and
original-stream checks still apply.

For a restored ending longer than 250 ms and shorter than 950 ms, validation
compares the stereo waveform inside the restored section, leaving room to
measure lag in both directions. The result appears in
`metrics.post_render_sync.restored_tail_window` with method `restored_waveform`.
Silence, truncated audio and ambiguous matches remain inconclusive.

#### Second sync check

The validation path retries weak matches automatically for a single continuous
AD segment that needed only a trim or delay. It requires at least 30 seconds of
overlap and limits trims and restored ends to 15 seconds each. It leaves the
rendered media alone.

- The original probes are three seconds long at 20%, 50% and 80% of the overlap.
  An inconclusive probe can use shared audio seven seconds earlier or later.
  Credit-splice and restored-tail checks must pass at their original positions.
- At an uncertain boundary, five adjacent three-second windows look for shared
  sound. The supplied track must also match the added stream at the edge.
- With at least 75% support across the original alignment, up to six weak
  intervals of 30–60 seconds can be rechecked. Each needs a fresh shared match
  that leaves at most 30 seconds on either side. Larger gaps, sparse global
  support, edits, retiming and stream or chapter failures still require review.
- A distinct peak (correlation at least 0.55 and separation at least 0.05) over
  81 ms off in either round prevents automatic clearance. Decode errors also
  keep the output under review.

When a retry runs, `metrics.post_render_sync.recheck` records the original
reasons and windows, every additional probe, and the outcome. The selected
`shared_windows` retain their actual measured timestamps. A timing check can
pass while another issue remains. Always check the top-level `verdict`.

Run the local regression suite with `python -m unittest discover -s tests -v`
from the checkout after installing the package in editable mode. The binary
packaging workflow is available by manual dispatch.

### Drag and Drop

You can drag files or folders directly into the GUI input lists. Unsupported extensions are ignored.

### Module Usage

You can also call it from Python:

```python
import describealign as da

da.combine("video.mp4", "audio_description.mp3")
```

## Test Media

Run the regression tests with `python -m unittest discover -s tests -v`.
These include a real FFmpeg mux with an oversized Windows command, multiple original
audio tracks, subtitles, and an additional AD track; generated media stays in a
temporary directory, not your media library.

The repo includes sample media under `test_media` so you can verify that your install is working without sacrificing one of your real files to the debugging gods.

If everything is behaving, you should get:

- a combined output file
- a matching alignment plot
- a text report explaining what happened

## Good Use Cases

- syncing audio description tracks to movies or TV episodes
- lining up dubbed or alternate-language audio against a source video
- generating accessibility-friendly playback versions
- making timing-adjusted outputs without re-encoding the entire video unnecessarily
- doing semi-lossless video edits by using edited audio as the alignment guide

## Caveats

- Better input similarity gives better results.
- Batch mode assumes filenames sort into the right order.
- Weird source edits, missing sections, or totally unrelated tracks can still confuse the alignment.
- You still need `ffmpeg` support available through the toolchain and dependencies.

This is automation, not sorcery. It is good automation, but it is still automation.

## Fork Notes

This repository is based on the original work by Julian Brown and keeps the core alignment workflow intact while adding Trenton-focused practical workflow improvements.

Most notably:

- support for keeping original audio while adding audio description as an additional track
- fixes around subtitle-bearing inputs
- improvements aimed at real local media-library workflows instead of just the clean-room demo path

## Credits

Original project:

- Julian Brown

Fork and workflow-focused enhancements:

- Trenton Smith

## License

GPLv3, same as the upstream project.
