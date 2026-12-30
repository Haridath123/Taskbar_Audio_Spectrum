# Live Audio Spectrum (Windows Taskbar Visualizer)

A lightweight, low-latency real-time audio spectrum overlay for the Windows taskbar written in Python. It captures system playback audio via WASAPI loopback, computes a logarithmic spectrum with per-band auto-gain, and renders a transparent, topmost layered window directly with Win32 `UpdateLayeredWindow` and OpenCV.

## Features

- **Direct system audio capture:** Uses `PyAudioWPatch` WASAPI loopback on the default Windows output device with no microphone required.
- **Low-latency DSP pipeline:** Asymmetric Hann/cosine window (~4 ms right-edge taper), per-channel FFT keeping the stereo maximum so panned highs stay visible, and auto-scaled zero-padding for smooth low-frequency curves.
- **Logarithmic scaling (1 band per pixel):** Horizontal detail scales 1:1 with window width `W`, combining linear interpolation in the lows with vectorized max-pooling (`np.maximum.reduceat`) in the highs so narrow peaks stay visible.
- **Per-band AGC with envelope smoothing:** Tracks each band's peak with instant upward response, slow wall-clock decay, a noise floor, a max boost cap, and an octave-scaled Gaussian blur (~0.2 octaves) so bass hills stay rounded instead of flattening out.
- **Post-AGC edge shaping:** Smooth raised-cosine S-curve roll-off on the low end (`20–30 Hz`) instead of a hard corner, paired with a configurable high-frequency lift above `10 kHz` so the edges stay balanced without fighting the AGC.
- **Native transparent overlay:** Borderless, non-activating, topmost tool window (`WS_EX_LAYERED`, `WS_EX_TOOLWINDOW`, `WS_EX_TOPMOST`, `WS_EX_NOACTIVATE`) rendered via a 32-bit premultiplied DIB section at up to 120 FPS with Windows 1 ms timer resolution.
- **Automatic parameter guardrails:** Sanitizes parameter ranges, scales silence timeouts with `CHUNK_SIZE`, clamps window position inside screen bounds, skips FFT work on unchanged audio buffers, and falls back to the driver default buffer size if `CHUNK_SIZE` is rejected.

## Requirements

- **OS:** Windows 10 or Windows 11 (uses Win32 `gdi32`, `user32`, `winmm`, `shcore`, and WASAPI loopback)
- **Python:** 3.8+ recommended

Python dependencies:

- `numpy`
- `opencv-python`
- `pywin32`
- `PyAudioWPatch`

## Installation

```bash
git clone <your-repo-url>
cd <your-repo-folder>
pip install numpy opencv-python pywin32 PyAudioWPatch
```

## Usage

Save the script (for example, as `audio_spectrum.py`) and run it:

```bash
python audio_spectrum.py
```

Startup logs print the active loopback device, sample rate, channel count, canvas size, FFT/padding dimensions, chunk duration, frequency range, gain, AGC parameters, and edge-shaping settings.

- **Exit:** Press `Ctrl+C` in the terminal (or `q` / `Esc` if the overlay window is focused; `WS_EX_NOACTIVATE` keeps normal clicks from focusing it).
- **Positioning:** Defaults to `hist_x = 830` and `hist_y = screen_h - h - 1` (clamped horizontally via `max(0, min(830, screen_w - w))` so it stays on screen on displays narrower than ~1580 px). Edit those lines inside `main()` to place it anywhere along your taskbar.

## Configuration

All primary tuning values sit near the top of the script:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `WIN_NAME` | `"Live Audio Spectrum"` | Window title used internally to look up the HWND |
| `W, H` | `750, 47` | Window width and height in pixels (`num_points` matches `W` 1:1) |
| `BG_ALPHA` | `0` | Background opacity (`0` transparent, `255` solid black); also controls grid-line opacity |
| `FILL_ALPHA` | `255` | Opacity of the shaded area under the curve (`0` for outline only) |
| `FFT_SIZE` | `1024` | Real audio window length in samples (~21.3 ms / ~46.9 Hz raw bin spacing at 48 kHz) |
| `CHUNK_SIZE` | `256` | Samples per audio callback (~5.3 ms at 48 kHz); lower values reduce update wait latency depending on driver support |
| `MIN_FREQ` | `20.0` | Left edge of the logarithmic frequency axis (Hz) |
| `MAX_FREQ` | `20000.0` | Right edge of the logarithmic frequency axis (Hz), clamped to Nyquist |
| `GAIN_SCALE` | `4` | Base multiplier applied after the noise floor and before AGC |
| `AGC_DECAY_TAU` | `2.5` | Seconds for each band's peak tracker to decay downward (pauses during silence) |
| `AGC_MAX_BOOST` | `30.0` | Maximum boost cap relative to `GAIN_SCALE` (~29.5 dB) |
| `AGC_NOISE_FLOOR` | `0.0003` | Raw FFT magnitude threshold subtracted before gain/AGC to keep faint hiss flat |
| `LOW_CUT_FREQ` | `30.0` | Hz where the low-end S-curve roll-off reaches `1.0x` (set `<= LOW_CUT_ZERO` to disable) |
| `LOW_CUT_ZERO` | `20.0` | Hz where the low-end S-curve roll-off reaches `0.0x` |
| `HIGH_BOOST_FREQ` | `10000.0` | Hz where the post-AGC high-frequency boost begins |
| `HIGH_BOOST_DB` | `6.0` | Lift slope in dB/octave above `HIGH_BOOST_FREQ` (~`1.5x` at 15 kHz, ~`2.0x` at 20 kHz) |

### Additional Inline Tweaks

A few styling and timing values are defined inside `main()` and `build_asymmetric_window()`:

- **Position:** `hist_x` (`830`) and `hist_y` (`screen_h - h - 1`)
- **Colors (BGRA order):** Fill `(110, 125, 130)`, outline `(255, 255, 255, 255)` (1 px anti-aliased), grid lines `(45, 45, 45)` at `0.2, 0.4, 0.6, 0.8` width fractions when `BG_ALPHA > 0`
- **Frame rate cap:** `frame_interval = 1.0 / 120.0` (~8.3 ms/frame, matching 120 Hz displays)
- **Visual falloff speed:** `0.09` s exponential decay constant (instant upward beat attack)
- **Top padding:** `top_pad = min(3, max(0, h // 12))` (3 px headroom at `H = 47`)
- **Window taper length:** `right_ms = 4.0` ms in `build_asymmetric_window()` (~192 samples at 48 kHz)
- **Zero-padding target:** `sample_rate / 6.0`, rounded to the next power of 2 and capped at `max(fft_size, 16384)` (`8192` at 48 kHz when `FFT_SIZE = 1024`)
- **Silence timeout:** `max(0.08, chunk_sec * 2.5)` so larger `CHUNK_SIZE` values don't blink between callbacks
- **Channel merge:** `.max(axis=0)` across channels (keeps louder panned stereo energy; `.mean(axis=0)` averages instead)
- **Topmost refresh:** Re-asserted via `SetWindowPos` every `60` frames

## How the Signal Pipeline Works

1. **WASAPI Loopback Capture:** A callback fills a rolling `(channels, fft_size)` float32 ring buffer with incoming playback frames.
2. **Windowing & FFT:** Multiplies by the asymmetric window, runs a zero-padded `rfft` per channel, takes the max across channels to preserve wide stereo highs, and normalizes by `* inv_win_sum` (`1.0 / window.sum()`).
3. **Log-Axis Resampling:** Interpolates low frequencies with `np.interp` for smooth curves and max-pools multi-bin high bands with `np.maximum.reduceat` to catch narrow transients.
4. **Noise Gate & Per-Band AGC:** Subtracts `AGC_NOISE_FLOOR`, scales by `GAIN_SCALE`, updates a decaying per-band peak tracker floored at `1 / AGC_MAX_BOOST`, and divides by `max(band_peak, gaussian_blur(band_peak))`.
5. **Post-AGC Shaping:** Multiplies by the low-frequency S-curve taper and high-frequency lift, then clips to `[0, 1]`.
6. **Layered Rendering:** Applies instant-attack / exponential-decay smoothing, draws premultiplied BGRA fill and anti-aliased curve into memory, copies to a top-down DIB section, and calls `UpdateLayeredWindow`.

## Understanding Resolution & Latency Trade-offs

`FFT_SIZE`, zero-padding (`fft_pad`), `CHUNK_SIZE`, and `W` each affect a different part of the graph:

- **`FFT_SIZE` (true frequency resolution & tail blur):** Sets how many real audio samples are analyzed ($\Delta f = f_s / N$). Larger values sharpen and narrow bass peaks, but keep older audio inside the window longer, creating more tail blur on fast bass runs. Reference values at 48 kHz:
  - `1024`: ~46.9 Hz raw spacing, ~21.3 ms window
  - `2048`: ~23.4 Hz raw spacing, ~42.7 ms window
  - `4096`: ~11.7 Hz raw spacing, ~85.3 ms window
  - `8192`: ~5.9 Hz raw spacing, ~170.7 ms window
- **Zero-padding (`fft_pad`, smooth curve upscaling):** Appends zeros before `rfft` to sample the same underlying DTFT more densely (~5.9 Hz spacing with `fft_pad = 8192` at 48 kHz). It smooths peak shapes and reduces scalloping loss without adding capture lag, though it cannot split two tones that already merged inside `FFT_SIZE`.
- **`CHUNK_SIZE` (update/wait lag, not peak sharpness):** Controls how many fresh samples arrive per audio callback (~5.3 ms / ~188 callbacks per second at `256`, or ~2.7 ms at `128`). Think of `FFT_SIZE` as the workbench holding recent audio and `CHUNK_SIZE` as the delivery box sliding new audio onto it. Shrinking `CHUNK_SIZE` reduces wait lag (with higher CPU/driver load), but does not shorten the tail blur caused by a large `FFT_SIZE`.
- **Asymmetric window (`right_ms = 4.0`):** Uses a long Hann rise over older samples and a short cosine taper at the newest edge, keeping beat attack responsive even at larger `FFT_SIZE` values at the cost of slightly wider skirts around pure sine tones.
- **Plot width (`num_points = W`):** Controls how many horizontal columns sample the spectrum (750 log-spaced bands at `W = 750`). Widening `W` adds detail mainly across the mids and highs; true bass separation remains governed by `FFT_SIZE`.

## Per-Band AGC & Edge Shaping Notes

- **Why per-band AGC doesn't truly undo EQ:** Each frequency band tracks its own decaying ceiling, so quiet treble or broad EQ cuts gradually recover while boosted bands settle back down. However, AGC cannot distinguish a static EQ boost from a genuinely bass-heavy song, so fast decay rates squash natural beat dynamics and deep EQ cuts can raise noise unless capped by `AGC_MAX_BOOST` and `AGC_NOISE_FLOOR`.
- **Low-end roll-off:** Uses a raised-cosine S-curve (`0.5 * (1 - cos(pi * t))` in log-frequency space) between `LOW_CUT_ZERO` and `LOW_CUT_FREQ` (~44 px wide at default `20–30 Hz` and `W = 750`) so the top shoulder rounds off smoothly instead of forming a sharp wedge. Raise `LOW_CUT_FREQ` (e.g., `35–45 Hz`) for a longer glide into the bottom-left corner, or set `LOW_CUT_FREQ = 25.0` for a tighter taper.
- **High-end lift:** Applied after AGC so normalization doesn't undo the boost. Lower `HIGH_BOOST_DB` to `3.0–4.0` if the right edge sits too high, or nudge `AGC_NOISE_FLOOR` slightly lower (e.g., `0.00015`) if subtle air/hi-hats are gated out.

## Capturing Pre-EQ Audio (Equalizer APO Behavior)

Shared-mode WASAPI loopback generally captures audio *after* Windows applies Equalizer APO effects, so EQ boosts and cuts typically move the waveform:

- **Optional `SFX/EFX` test (driver-dependent):** In Equalizer APO's Configurator/Device Selector under **Troubleshooting options**, selecting `Install as SFX/EFX`, unchecking **Pre-mix: Install APO**, keeping **Post-mix: Install APO** checked, placing `Stage: post-mix` at the top of `config.txt`, and restarting Windows/Windows Audio can put loopback before EFX on some setups. On many Windows builds and drivers, however, WASAPI loopback still includes EFX even after a reboot.
- **Reliable split via virtual cable (e.g., VB-CABLE):** Send app playback to a clean default virtual device (**CABLE Input**, with Equalizer APO unchecked on it), let `audio_spectrum.py` capture that default device's loopback, and enable **Listen to this device** on **CABLE Output** targeting your physical speakers/headphones (where Equalizer APO stays enabled). Match sample rates (e.g., `48000 Hz`) on both devices.
  - Trade-offs: Windows' **Listen to this device** typically adds roughly **30–100 ms** of speaker delay (visuals appear slightly ahead of sound). Volume changes on your real speakers keep the visualizer height unchanged, while volume changes on **CABLE Input** or inside the app scale the waveform.
  - **Voicemeeter alternative:** Can lower routing delay compared to "Listen to this device"; using **MME** for Hardware Out `A1` keeps Equalizer APO active through the shared-mode engine, whereas `WDM` exclusive mode or `KS` may bypass it.
- **Code-only alternatives (limited):** The Windows Process Loopback API (`ActivateAudioInterfaceAsync` with `VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK`, Windows 10 build 20348+ / Windows 11) taps audio upstream of endpoint mixing but isn't wrapped by `PyAudioWPatch` (requires a C++/C# helper or COM bindings). Inverting basic `config.txt` filters mathematically in Python only approximates mild linear EQ curves and cannot recover clipped peaks, deep cuts, or VST effects.

## Notes & Troubleshooting

- **Check the FFT normalization operator before running/committing:** Make sure the `fft_mag` calculation multiplies by `* inv_win_sum`—not `- inv_win_sum`, which is valid Python inside parentheses and fails silently with distorted output:
  ```python
  fft_mag = (
      np.abs(np.fft.rfft(windowed, n=fft_pad, axis=-1))
      .astype(np.float32, copy=False)
      .max(axis=0)
      * inv_win_sum
  )
  ```
- **Audio stops after switching headphones/speakers:** The script locks onto the default output device detected at startup; restart it after changing the active Windows playback device.
- **Driver rejects `CHUNK_SIZE`:** If a device fails to open with your chosen `CHUNK_SIZE`, the script prints a warning and falls back to `frames_per_buffer=0` (driver default).
- **High-frequency edge stays flat on quiet tracks:** Slightly lower `AGC_NOISE_FLOOR` (e.g., `0.00015`) or increase `HIGH_BOOST_DB`.
- **Overlay scaling & placement:** Per-monitor DPI awareness (`SetProcessDpiAwareness(2)`) is requested automatically, and `HWND_TOPMOST` is re-asserted every 60 frames so the overlay stays above the taskbar.