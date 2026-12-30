import ctypes
from ctypes import wintypes
import configparser
import os
import sys
import threading
import time
import numpy as np
import cv2
import win32api
import win32gui
import win32con
import pyaudiowpatch as pyaudio

# Resolve folder next to the .exe (when frozen) or script (when running via Python)
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_PATH = os.path.join(APP_DIR, "config.ini")

DEFAULT_CONFIG = """\
[Window]
# Window title (internal identifier)
win_name = Live Audio Spectrum
# Width and height in pixels (width also sets horizontal graph resolution 1:1)
width = 750
height = 47
# Horizontal X position on the taskbar (auto-clamped to screen width)
pos_x = 830
# Background opacity: 0 = fully transparent, 255 = solid black
bg_alpha = 0
# Shaded fill opacity under the curve: 0 = outline only, 255 = solid fill
fill_alpha = 255

[Audio]
# Real audio FFT window size (larger = sharper bass resolution, slightly more latency)
fft_size = 1024
# Samples per audio callback (256 = ~5.3 ms at 48 kHz; lower = snappier response)
chunk_size = 256
# Visible frequency range in Hz (left edge to right edge, logarithmic scale)
min_freq = 20.0
max_freq = 20000.0
# Overall base height multiplier before AGC
gain_scale = 3.0

[AGC]
# Per-band Automatic Gain Control (keeps quiet songs visible and loud songs controlled)
# Seconds for each band's peak tracker to fall back down (higher = steadier, lower = faster pumping)
decay_tau = 6.0
# Max boost multiplier cap above gain_scale (lower = less over-amplification on sudden hits)
max_boost = 10.0
# Raw FFT magnitude cutoff to keep silence/hiss flat at the bottom
noise_floor = 0.0003

[Shaping]
# Post-AGC low-frequency smooth S-curve roll-off (tapers sub-bass cleanly to 0)
# Hz where the roll-off reaches 1.0x (full level)
low_cut_freq = 30.0
# Hz where the taper reaches 0.0x (silent)
low_cut_zero = 20.0

# Post-AGC low-frequency gain slope (affects frequencies below low_gain_freq)
# Hz where the low-end slope starts
low_gain_freq = 200.0
# dB per octave below low_gain_freq (+ boosts bass, - cuts bass, 0 = flat)
low_gain_db = -2.0

# Post-AGC high-frequency boost slope (affects frequencies above high_boost_freq)
# Hz where the high-end lift starts
high_boost_freq = 3000.0
# dB per octave lift above high_boost_freq (0 = flat)
high_boost_db = 5.0
"""


def load_config():
    """Create config.ini if missing, then load all settings with safe fallbacks."""
    if not os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(DEFAULT_CONFIG)
            print(f"Created default config: {CONFIG_PATH}")
        except Exception as e:
            print(f"Warning: Could not create config.ini ({e}). Using built-in defaults.")

    cfg = configparser.ConfigParser()
    try:
        cfg.read(CONFIG_PATH, encoding="utf-8")
    except Exception as e:
        print(f"Warning: Could not parse config.ini ({e}). Using built-in defaults.")

    return {
        "win_name": cfg.get("Window", "win_name", fallback="Live Audio Spectrum"),
        "width": cfg.getint("Window", "width", fallback=750),
        "height": cfg.getint("Window", "height", fallback=47),
        "pos_x": cfg.getint("Window", "pos_x", fallback=830),
        "bg_alpha": cfg.getint("Window", "bg_alpha", fallback=0),
        "fill_alpha": cfg.getint("Window", "fill_alpha", fallback=255),
        "fft_size": cfg.getint("Audio", "fft_size", fallback=1024),
        "chunk_size": cfg.getint("Audio", "chunk_size", fallback=256),
        "min_freq": cfg.getfloat("Audio", "min_freq", fallback=20.0),
        "max_freq": cfg.getfloat("Audio", "max_freq", fallback=20000.0),
        "gain_scale": cfg.getfloat("Audio", "gain_scale", fallback=3.0),
        "agc_decay_tau": cfg.getfloat("AGC", "decay_tau", fallback=6.0),
        "agc_max_boost": cfg.getfloat("AGC", "max_boost", fallback=10.0),
        "agc_noise_floor": cfg.getfloat("AGC", "noise_floor", fallback=0.0003),
        "low_cut_freq": cfg.getfloat("Shaping", "low_cut_freq", fallback=30.0),
        "low_cut_zero": cfg.getfloat("Shaping", "low_cut_zero", fallback=20.0),
        "low_gain_freq": cfg.getfloat("Shaping", "low_gain_freq", fallback=200.0),
        "low_gain_db": cfg.getfloat("Shaping", "low_gain_db", fallback=-2.0),
        "high_boost_freq": cfg.getfloat("Shaping", "high_boost_freq", fallback=3000.0),
        "high_boost_db": cfg.getfloat("Shaping", "high_boost_db", fallback=5.0),
    }


# Hardware / Win32 access
gdi32 = ctypes.WinDLL('gdi32')
user32 = ctypes.windll.user32
winmm = ctypes.WinDLL('winmm')

# 64-bit safe GDI/User32/WinMM signatures
winmm.timeBeginPeriod.argtypes = [wintypes.UINT]
winmm.timeBeginPeriod.restype = wintypes.UINT
winmm.timeEndPeriod.argtypes = [wintypes.UINT]
winmm.timeEndPeriod.restype = wintypes.UINT

user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    ctypes.POINTER(wintypes.SIZE), wintypes.HDC, ctypes.POINTER(wintypes.POINT),
    wintypes.COLORREF, ctypes.c_void_p, wintypes.DWORD
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


def next_pow2(n):
    return 1 << (max(1, int(n)) - 1).bit_length()


def build_asymmetric_window(size, sample_rate, right_ms=4.0):
    """Long Hann rise over past samples, short cosine taper (~right_ms) at the newest edge."""
    if size < 4:
        return np.ones(max(1, size), dtype=np.float32)
    target_right = int(round(sample_rate * (right_ms / 1000.0)))
    right_len = min(max(8, target_right), size // 2)
    left_len = size - right_len
    left = 0.5 * (1.0 - np.cos(np.pi * np.arange(left_len, dtype=np.float32) / left_len))
    right = 0.5 * (1.0 + np.cos(np.pi * np.arange(1, right_len + 1, dtype=np.float32) / right_len))
    return np.concatenate((left, right)).astype(np.float32)


def get_loopback_device(p):
    """Find the Windows WASAPI loopback device for the default output speakers."""
    wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
    default_speakers = p.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
    if not default_speakers["isLoopbackDevice"]:
        for loopback in p.get_loopback_device_info_generator():
            if default_speakers["name"] in loopback["name"]:
                return loopback
        raise RuntimeError("Could not find WASAPI loopback device for default speakers.")
    return default_speakers


def main():
    cfg = load_config()
    print(f"Config: {CONFIG_PATH}")

    # Sanitize user-configurable parameters so extreme values won't break rendering or math
    win_name = cfg["win_name"] or "Live Audio Spectrum"
    w = max(16, int(cfg["width"]))
    h = max(8, int(cfg["height"]))
    pos_x = int(cfg["pos_x"])
    bg_alpha = int(np.clip(cfg["bg_alpha"], 0, 255))
    fill_alpha = int(np.clip(cfg["fill_alpha"], 0, 255))
    fft_size = max(64, int(cfg["fft_size"]))
    chunk_size = max(16, int(cfg["chunk_size"]))
    gain_scale = max(0.0, float(cfg["gain_scale"]))
    gain_scale_f = np.float32(gain_scale)

    agc_decay_tau = max(0.05, float(cfg["agc_decay_tau"]))
    agc_max_boost = max(1.0, float(cfg["agc_max_boost"]))
    agc_noise_floor = np.float32(max(0.0, float(cfg["agc_noise_floor"])))
    agc_floor = np.float32(1.0 / agc_max_boost)

    low_cut_freq = max(1.0, float(cfg["low_cut_freq"]))
    low_cut_zero = max(1.0, float(cfg["low_cut_zero"]))
    low_gain_freq = max(1.0, float(cfg["low_gain_freq"]))
    low_gain_db = float(cfg["low_gain_db"])
    high_boost_freq = max(1.0, float(cfg["high_boost_freq"]))
    high_boost_db = max(0.0, float(cfg["high_boost_db"]))

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()

    timer_active = (winmm.timeBeginPeriod(1) == 0)

    p = pyaudio.PyAudio()
    stream = None
    hdc_screen = None
    hdc_mem = None
    hbmp = None
    old_bmp = None

    try:
        device = get_loopback_device(p)
    except Exception as e:
        print(f"Audio initialization error: {e}")
        p.terminate()
        if timer_active:
            winmm.timeEndPeriod(1)
        return

    sample_rate = int(device["defaultSampleRate"])
    channels = max(1, int(device["maxInputChannels"]))

    # Clamp frequency range safely to [1 Hz, Nyquist] and swap if reversed
    nyquist = max(2.0, sample_rate / 2.0)
    min_f = float(cfg["min_freq"])
    max_f = float(cfg["max_freq"])
    if min_f > max_f:
        min_f, max_f = max_f, min_f
    min_f = min(max(1.0, min_f), nyquist - 1.0)
    max_f = min(max(min_f + 1.0, max_f), nyquist)

    # Auto-scale zero-padding: target ~6 Hz spacing for smooth lows (8192 at 48 kHz with FFT_SIZE=1024)
    desired_pad = max(fft_size, int(sample_rate / 6.0))
    fft_pad = next_pow2(min(desired_pad, max(fft_size, 16384)))

    # Scale silence timeout with chunk duration so large CHUNK_SIZE values don't blink between callbacks
    chunk_sec = chunk_size / float(sample_rate)
    silence_timeout = max(0.08, chunk_sec * 2.5)

    # Scale asymmetric right taper to ~4 ms regardless of sample rate, clamped safely for small FFT_SIZE
    window = build_asymmetric_window(fft_size, sample_rate, right_ms=4.0)
    inv_win_sum = np.float32(1.0 / max(float(window.sum()), 1e-12))

    print(f"Capturing system audio from: {device['name']} ({sample_rate} Hz, {channels} ch)")
    print(
        f"Canvas: {w}x{h} | BG/Fill alpha: {bg_alpha}/{fill_alpha} | "
        f"FFT: {fft_size} (pad {fft_pad}) | Chunk: {chunk_size} ({chunk_sec * 1000:.1f} ms) | "
        f"Range: {min_f:.0f}-{max_f:.0f} Hz | Gain: {gain_scale:g} | "
        f"AGC: tau={agc_decay_tau:g}s, max={agc_max_boost:g}x, floor={float(agc_noise_floor):g} | "
        f"Low cut: {low_cut_zero:.0f}->{low_cut_freq:.0f} Hz smooth | "
        f"Low gain: {low_gain_db:+g} dB/oct <{low_gain_freq:.0f} Hz | "
        f"High boost: +{high_boost_db:g} dB/oct >{high_boost_freq:.0f} Hz"
    )
    print("Press Ctrl+C to exit.")

    # Separate channel buffer preserves wide/panned stereo highs
    audio_buffer = np.zeros((channels, fft_size), dtype=np.float32)
    buffer_lock = threading.Lock()
    new_audio_event = threading.Event()
    last_audio_time = [0.0]
    audio_version = [0]

    def audio_callback(in_data, frame_count, time_info, status):
        samples = np.frombuffer(in_data, dtype=np.float32)
        usable = (len(samples) // channels) * channels
        if usable > 0:
            frames = samples[:usable].reshape(-1, channels).T if channels > 1 else samples[:usable].reshape(1, -1)
            n = frames.shape[1]
            with buffer_lock:
                if n >= fft_size:
                    audio_buffer[:] = frames[:, -fft_size:]
                else:
                    audio_buffer[:, :-n] = audio_buffer[:, n:]
                    audio_buffer[:, -n:] = frames
                last_audio_time[0] = time.perf_counter()
                audio_version[0] += 1
            new_audio_event.set()
        return (None, pyaudio.paContinue)

    try:
        try:
            stream = p.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=sample_rate,
                input=True,
                input_device_index=device["index"],
                frames_per_buffer=chunk_size,
                stream_callback=audio_callback,
            )
        except Exception as e:
            print(f"Audio driver rejected CHUNK_SIZE={chunk_size} ({e}); falling back to driver default.")
            stream = p.open(
                format=pyaudio.paFloat32,
                channels=channels,
                rate=sample_rate,
                input=True,
                input_device_index=device["index"],
                frames_per_buffer=0,
                stream_callback=audio_callback,
            )
        stream.start_stream()

        # Position on taskbar, clamped on screen
        screen_w = win32api.GetSystemMetrics(0)
        screen_h = win32api.GetSystemMetrics(1)
        hist_x = max(0, min(pos_x, screen_w - w))
        hist_y = max(0, screen_h - h - 1)

        cv2.namedWindow(win_name, cv2.WINDOW_NORMAL)
        cv2.waitKey(10)

        hwnd = win32gui.FindWindow(None, win_name)
        if hwnd:
            win32gui.SetWindowLong(hwnd, win32con.GWL_STYLE, win32con.WS_POPUP | win32con.WS_VISIBLE)
            exstyle = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            exstyle = (
                exstyle
                | win32con.WS_EX_LAYERED
                | win32con.WS_EX_TOOLWINDOW
                | win32con.WS_EX_TOPMOST
                | win32con.WS_EX_NOACTIVATE
            ) & ~win32con.WS_EX_APPWINDOW
            win32gui.SetWindowLong(hwnd, win32con.GWL_EXSTYLE, exstyle)

            win32gui.SetWindowPos(
                hwnd,
                win32con.HWND_TOPMOST,
                hist_x,
                hist_y,
                w,
                h,
                win32con.SWP_FRAMECHANGED
                | win32con.SWP_SHOWWINDOW
                | win32con.SWP_NOACTIVATE
                | win32con.SWP_NOSENDCHANGING,
            )

        # Create 32-bit top-down DIB section for UpdateLayeredWindow
        hdc_screen = user32.GetDC(None)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h  # Top-down
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc_mem, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            raise RuntimeError("Failed to allocate DIB section for layered window.")
        old_bmp = gdi32.SelectObject(hdc_mem, hbmp)

        pt_dst = wintypes.POINT(hist_x, hist_y)
        pt_src = wintypes.POINT(0, 0)
        wnd_size = wintypes.SIZE(w, h)
        blend = BLENDFUNCTION(0, 0, 255, 1)  # AC_SRC_OVER, SourceConstantAlpha=255, AC_SRC_ALPHA

        # Logarithmic X-axis mapping (min_f -> max_f, 1 band per horizontal pixel)
        fft_freqs = np.fft.rfftfreq(fft_pad, d=1.0 / sample_rate)
        n_bins = len(fft_freqs)
        num_points = w
        bin_edges = np.logspace(np.log10(min_f), np.log10(max_f), num_points + 1)
        bin_centers = np.sqrt(bin_edges[:-1] * bin_edges[1:])
        bin_idx = np.searchsorted(fft_freqs, bin_edges, side='left')
        if max_f >= nyquist:
            bin_idx[-1] = n_bins

        pool_bands = np.flatnonzero((bin_idx[1:] > bin_idx[:-1]) & (bin_idx[:-1] < n_bins))
        pool_starts = bin_idx[pool_bands]
        pool_end = int(min(bin_idx[pool_bands[-1] + 1], n_bins)) if len(pool_bands) else 0

        # Smooth raised-cosine S-curve roll-off from LOW_CUT_ZERO (0.0x) to LOW_CUT_FREQ (1.0x)
        if low_cut_freq > low_cut_zero:
            t = np.clip(
                np.log(bin_centers / low_cut_zero) / np.log(low_cut_freq / low_cut_zero),
                0.0,
                1.0,
            )
            low_cut = 0.5 * (1.0 - np.cos(np.pi * t))
        else:
            low_cut = np.ones_like(bin_centers, dtype=np.float64)

        # Smooth +/-dB/octave gain below LOW_GAIN_FREQ (post-AGC)
        low_gain = np.maximum(1.0, low_gain_freq / bin_centers) ** (low_gain_db / 6.0206)

        # Smooth +dB/octave boost above HIGH_BOOST_FREQ (post-AGC)
        high_boost = np.maximum(1.0, bin_centers / high_boost_freq) ** (high_boost_db / 6.0206)
        post_agc_gain = (low_cut * low_gain * high_boost).astype(np.float32)

        # Scale horizontal AGC envelope blur to ~0.2 octaves so bass hills stay round
        octaves = max(float(np.log2(max_f / min_f)), 0.5)
        px_per_oct = w / octaves
        agc_sigma = float(np.clip(px_per_oct * 0.20, 1.0, w / 4.0))
        agc_ksize = max(3, int(round(agc_sigma * 4.0)) | 1)

        # Top breathing room scales down on short windows (keeps 3 px pad at H=47)
        top_pad = min(3, max(0, h // 12))
        usable_h = max(1, h - 1 - top_pad)

        # Prebuild premultiplied base_bg so BG_ALPHA and FILL_ALPHA composite accurately at any value
        base_bg = np.zeros((h, w, 4), dtype=np.uint8)
        base_bg[:, :, 3] = bg_alpha
        if bg_alpha > 0:
            grid_val = (45 * bg_alpha) // 255
            for frac in (0.2, 0.4, 0.6, 0.8):
                gx = int(w * frac)
                if 0 <= gx < w:
                    cv2.line(base_bg, (gx, 0), (gx, h - 1), (grid_val, grid_val, grid_val, bg_alpha), 1)

        fill_premul = (
            (110 * fill_alpha) // 255,
            (125 * fill_alpha) // 255,
            (130 * fill_alpha) // 255,
            fill_alpha,
        )
        fill_premul_arr = np.array(fill_premul, dtype=np.uint16)
        inv_fill_alpha = 255 - fill_alpha
        need_blend_fill = (0 < fill_alpha < 255 and bg_alpha > 0)
        fill_mask = np.empty((h, w), dtype=np.uint8) if need_blend_fill else None

        # Preallocated loop buffers
        windowed = np.empty((channels, fft_size), dtype=np.float32)
        base = np.empty(num_points, dtype=np.float32)
        denom = np.empty(num_points, dtype=np.float32)
        band_peak = np.full(num_points, agc_floor, dtype=np.float32)
        band_peak_2d = band_peak.reshape(1, -1)
        blurred_peak_2d = np.empty((1, num_points), dtype=np.float32)
        blurred_peak = blurred_peak_2d.ravel()

        canvas = np.empty((h, w, 4), dtype=np.uint8)
        curve_pts = np.empty((num_points, 2), dtype=np.int32)
        curve_pts[:, 0] = np.arange(w, dtype=np.int32)
        poly_pts = np.empty((num_points + 2, 2), dtype=np.int32)
        poly_pts[0] = (0, h - 1)
        poly_pts[-1] = (w - 1, h - 1)

        target = np.zeros(num_points, dtype=np.float32)
        smoothed = np.zeros(num_points, dtype=np.float32)
        frame_interval = 1.0 / 120.0
        last_render = time.perf_counter()
        prev_time = last_render
        agc_last_time = last_render
        last_ver = 0
        frame_count = 0

        while True:
            new_audio_event.wait(timeout=frame_interval)
            now = time.perf_counter()
            elapsed = now - last_render
            if elapsed < frame_interval:
                time.sleep(frame_interval - elapsed)
                now = time.perf_counter()
            new_audio_event.clear()

            dt = min(max(now - prev_time, 1e-4), 0.1)
            prev_time = now
            last_render = now

            with buffer_lock:
                ver = audio_version[0]
                last_ts = last_audio_time[0]
                has_new_audio = (ver != last_ver)
                if has_new_audio:
                    np.multiply(audio_buffer, window, out=windowed)
                    last_ver = ver

            if now - last_ts > silence_timeout:
                target.fill(0.0)
                agc_last_time = now
            elif has_new_audio:
                agc_dt = min(max(now - agc_last_time, 1e-4), 0.25)
                agc_last_time = now

                # Per-channel FFT, max across channels to preserve wide stereo highs
                fft_mag = (
                    np.abs(np.fft.rfft(windowed, n=fft_pad, axis=-1))
                    .astype(np.float32, copy=False)
                    .max(axis=0)
                    * inv_win_sum
                )

                # Interpolate low frequencies (smooth curve) + max-pool high bands (catch narrow peaks)
                spec = np.interp(bin_centers, fft_freqs, fft_mag).astype(np.float32, copy=False)
                if len(pool_bands):
                    pooled = np.maximum.reduceat(fft_mag[:pool_end], pool_starts)
                    spec[pool_bands] = np.maximum(spec[pool_bands], pooled)

                # Noise gate + base gain
                np.subtract(spec, agc_noise_floor, out=base)
                np.maximum(base, np.float32(0.0), out=base)
                base *= gain_scale_f

                # Per-band AGC: slow wall-clock decay, instant upward catch, capped floor
                band_peak *= np.float32(np.exp(-agc_dt / agc_decay_tau))
                np.maximum(band_peak, agc_floor, out=band_peak)
                np.maximum(band_peak, base, out=band_peak)

                # Octave-smoothed peak envelope prevents boxy bass hills and jagged neighbor spikes
                cv2.GaussianBlur(
                    band_peak_2d, (agc_ksize, 1), agc_sigma,
                    dst=blurred_peak_2d, sigmaY=0, borderType=cv2.BORDER_REPLICATE
                )
                np.maximum(band_peak, blurred_peak, out=denom)

                np.divide(base, denom, out=target)
                target *= post_agc_gain
                np.clip(target, np.float32(0.0), np.float32(1.0), out=target)

            # Instant beat attack + smooth frame-rate-independent decay
            decay_alpha = np.float32(1.0 - np.exp(-dt / 0.09))
            rising = target > smoothed
            smoothed[rising] = target[rising]
            smoothed[~rising] += (target[~rising] - smoothed[~rising]) * decay_alpha

            curve_pts[:, 1] = np.clip((h - 1 - smoothed * usable_h).astype(np.int32), 0, h - 1)
            poly_pts[1:-1] = curve_pts

            np.copyto(canvas, base_bg)

            # Shaded fill (skipped when FILL_ALPHA == 0; alpha-composited over BG when both are translucent)
            if fill_alpha == 255 or (fill_alpha > 0 and bg_alpha == 0):
                cv2.fillPoly(canvas, [poly_pts], fill_premul)
            elif need_blend_fill:
                fill_mask.fill(0)
                cv2.fillPoly(fill_mask, [poly_pts], 255)
                m = fill_mask > 0
                canvas[m] = (
                    fill_premul_arr + (canvas[m].astype(np.uint16) * inv_fill_alpha) // 255
                ).astype(np.uint8)

            # 100% opaque white line (canvas is already premultiplied so LINE_AA blends cleanly)
            cv2.polylines(canvas, [curve_pts], False, (255, 255, 255, 255), 1, cv2.LINE_AA)

            ctypes.memmove(bits_ptr, canvas.ctypes.data, canvas.nbytes)
            if hwnd:
                user32.UpdateLayeredWindow(
                    hwnd, hdc_screen, ctypes.byref(pt_dst), ctypes.byref(wnd_size),
                    hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(blend), 2  # ULW_ALPHA
                )
                frame_count += 1
                if frame_count % 60 == 0:
                    win32gui.SetWindowPos(
                        hwnd,
                        win32con.HWND_TOPMOST,
                        0, 0, 0, 0,
                        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
                    )

            if (cv2.waitKey(1) & 0xFF) in (ord("q"), 27):
                break
    except KeyboardInterrupt:
        pass
    finally:
        if stream is not None:
            stream.stop_stream()
            stream.close()
        p.terminate()
        if hdc_mem and old_bmp:
            gdi32.SelectObject(hdc_mem, old_bmp)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        if hdc_screen:
            user32.ReleaseDC(None, hdc_screen)
        cv2.destroyAllWindows()
        if timer_active:
            winmm.timeEndPeriod(1)


if __name__ == "__main__":
    main()