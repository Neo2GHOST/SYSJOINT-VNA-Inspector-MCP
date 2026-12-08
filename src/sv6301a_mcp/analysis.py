"""Evaluation of measured S-parameters (no hardware access)."""

import numpy as np

C0 = 299_792_458.0
Z0 = 50.0


def db(x) -> np.ndarray:
    return 20 * np.log10(np.maximum(np.abs(x), 1e-9))


def vswr(s11) -> np.ndarray:
    m = np.minimum(np.abs(s11), 0.999)
    return (1 + m) / (1 - m)


def impedance(s11) -> np.ndarray:
    d = 1 - np.asarray(s11, dtype=complex)
    return Z0 * (1 + s11) / np.where(np.abs(d) < 1e-9, 1e-9, d)


def group_delay(freq, s21) -> np.ndarray | None:
    if len(freq) < 3 or np.any(np.diff(freq) <= 0):
        return None
    return -np.gradient(np.unwrap(np.angle(s21)), 2 * np.pi * freq)


def crossing(freq, y, level, i, j) -> float:
    """Frequency where y crosses level between the neighbouring points i and j."""
    if y[i] == y[j]:
        return float(freq[i])
    return float(freq[i] + (freq[j] - freq[i]) * (level - y[i]) / (y[j] - y[i]))


def bands(freq, y, level) -> list[dict]:
    """Contiguous ranges where y <= level, with interpolated edges."""
    ok = y <= level
    out, i, n = [], 0, len(freq)
    while i < n:
        if not ok[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and ok[j + 1]:
            j += 1
        lo = crossing(freq, y, level, i - 1, i) if i else float(freq[0])
        hi = crossing(freq, y, level, j, j + 1) if j + 1 < n else float(freq[-1])
        out.append(
            {
                "start_hz": round(lo),
                "stop_hz": round(hi),
                "width_hz": round(hi - lo),
                "cut_by_sweep_edge": i == 0 or j == n - 1,
            }
        )
        i = j + 1
    return out


def point(freq, s11, s21, i) -> dict:
    z = impedance(s11[i])
    return {
        "frequency_hz": float(freq[i]),
        "s11_db": round(float(db(s11[i])), 2),
        "vswr": round(float(vswr(s11[i])), 3),
        "z_ohm": [round(float(z.real), 2), round(float(z.imag), 2)],
        "s21_db": round(float(db(s21[i])), 2),
        "s21_phase_deg": round(float(np.degrees(np.angle(s21[i]))), 2),
    }


def dips(y, depth: float = 3.0, limit: int = 8) -> list[int]:
    """Indices of minima at least `depth` below the highest value on each side (as far as no lower value follows)."""
    found = []
    for i in range(1, len(y) - 1):
        lower_l = np.nonzero(y[:i] < y[i])[0]
        lower_r = np.nonzero(y[i + 1 :] <= y[i])[0]
        left = y[(lower_l[-1] + 1 if len(lower_l) else 0) : i + 1].max()
        right = y[i : (i + 1 + lower_r[0] if len(lower_r) else len(y))].max()
        if min(left, right) - y[i] >= depth:
            found.append(i)
    return sorted(found, key=lambda k: y[k])[:limit]


def s11_summary(freq, s11, s21, vswr_limit: float) -> dict:
    y = db(s11)
    return {
        "best_match": point(freq, s11, s21, int(np.argmin(y))),
        "dips": [point(freq, s11, s21, i) for i in dips(y)],
        "worst_s11_db": round(float(y.max()), 2),
        "vswr_limit": vswr_limit,
        "bands_below_vswr_limit": bands(freq, vswr(s11), vswr_limit)[:20],
    }


def s21_summary(freq, s21, level_db: float) -> dict:
    """Maximum, minimum and the band around the maximum, `level_db` below it."""
    y = db(s21)
    k, lo_i = int(np.argmax(y)), int(np.argmin(y))
    level = y[k] - abs(level_db)
    i = j = k
    while i > 0 and y[i - 1] >= level:
        i -= 1
    while j < len(y) - 1 and y[j + 1] >= level:
        j += 1
    lo = crossing(freq, y, level, i - 1, i) if i else None
    hi = crossing(freq, y, level, j, j + 1) if j < len(y) - 1 else None
    band = {
        "relative_level_db": -abs(level_db),
        "lower_edge_hz": None if lo is None else round(lo),
        "upper_edge_hz": None if hi is None else round(hi),
    }
    if lo is not None and hi is not None and hi > lo:
        center = (lo + hi) / 2
        band |= {"center_hz": round(center), "bandwidth_hz": round(hi - lo), "loaded_q": round(center / (hi - lo), 2)}
    out = {
        "max": {"frequency_hz": float(freq[k]), "s21_db": round(float(y[k]), 2)},
        "min": {"frequency_hz": float(freq[lo_i]), "s21_db": round(float(y[lo_i]), 2)},
        "median_db": round(float(np.median(y)), 2),
        "band_around_max": band,
    }
    gd = group_delay(freq, s21)
    if gd is not None and y[k] > -40:  # meaningless in the noise
        out["group_delay_in_band_ns"] = round(float(np.median(gd[i : j + 1])) * 1e9, 3)
    if y[k] < -50:
        out["note"] = "S21 is only noise/leakage: nothing is connected between the ports, or the DUT blocks everywhere"
    return out


def distance_domain(freq, s11, velocity_factor: float, max_peaks: int, threshold_db: float) -> dict:
    """Band-pass impulse response of S11 (Blackman window): distances of reflections from the calibration plane."""
    if not 0.1 <= velocity_factor <= 1:
        raise ValueError("velocity_factor must be 0.1 to 1")
    n = len(freq)
    span = float(freq[-1] - freq[0])
    if span <= 0:
        raise ValueError("The sweep span must not be zero")
    step = span / (n - 1)
    if np.any(np.abs(freq - freq[0] - step * np.arange(n)) > 0.1 * step):
        raise ValueError("The frequency grid is not equidistant; use a wider span or fewer points")
    window = np.blackman(n)
    size = 1 << int(np.ceil(np.log2(8 * n)))
    y = db(np.fft.ifft(s11 * window, size) * size / window.sum())
    unit = C0 * velocity_factor / 2  # distance per second of round-trip time
    dist = np.arange(size) / (size * step) * unit
    resolution = 3 * unit / span
    peaks = [i for i in range(size // 2) if y[i] >= threshold_db and y[i] >= y[i - 1] and y[i] > y[i + 1]]
    kept: list[int] = []
    for i in sorted(peaks, key=lambda i: -y[i]):
        if all(abs(dist[i] - dist[j]) >= resolution for j in kept):
            kept.append(i)
        if len(kept) == max_peaks:
            break
    return {
        "reflections": [
            {
                "distance_m": round(float(dist[i]), 4),
                "round_trip_ns": round(float(dist[i] / unit * 1e9), 4),
                "magnitude_db": round(float(y[i]), 2),
            }
            for i in sorted(kept)
        ],
        "resolution_m": round(resolution, 4),
        "unambiguous_distance_m": round(float(unit / step) / 2, 3),
        "velocity_factor": velocity_factor,
    }
