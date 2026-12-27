"""Use the ROGII ensembles in the manual region tool."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import sys

import cv2
import numpy as np
from PIL import Image


@lru_cache(maxsize=2)
def runtime(calibrated):
    root = Path(__file__).resolve().parents[1]
    for folder in ("src", "experiments"):
        path = str(root / folder)
        if path not in sys.path:
            sys.path.insert(0, path)
    from compare_atlas_ensemble import load_ensemble
    from coreml_scan_inference import predict_coreml_members

    if not calibrated:
        worker, model = load_ensemble()
        return worker, model, predict_coreml_members, None

    import rogii_metric
    from audit_windowed_combined import memory_decoder

    assets = root / "experiments/coreml-benchmark"
    if str(assets / "dependencies") not in sys.path:
        sys.path.append(str(assets / "dependencies"))
    import coremltools as ct

    weights = root / "experiments/directional-hard-cases"
    calibration = json.loads((weights / "calibration.json").read_text())
    conversion = json.loads((assets / "hard-directional-tile.json").read_text())
    with (weights / "directional_foreground_unet.pt").open("rb") as checkpoint:
        digest = hashlib.file_digest(checkpoint, "sha256").hexdigest()
    lookup = np.asarray(calibration["lookup"])
    if (digest != calibration["checkpoint"] or digest != conversion["directional_weights_sha256"]
            or lookup.shape != (256,) or lookup.dtype.kind not in "iu"
            or lookup[0] != 0 or lookup[-1] != 255 or np.any(lookup[1:] < lookup[:-1])):
        raise RuntimeError("The calibrated ROGII model has inconsistent assets")

    sys.modules["metric"] = rogii_metric
    worker = memory_decoder()
    model = ct.models.MLModel(str(assets / "hard-directional-members.mlpackage"),
                             compute_units=ct.ComputeUnit.CPU_AND_NE)
    return worker, model, predict_coreml_members, lookup.astype(np.uint8)


def clip_track(curve, box):
    left, top, right, bottom = box
    bounds = tuple(map(int, (left, top, right - left, bottom - top)))
    parts, part = [], []
    previous = None
    for point in [*curve, None]:
        if previous is not None and point is not None:
            inside, a, b = cv2.clipLine(bounds, tuple(previous), tuple(point))
        else:
            inside = False
        if not inside or part and (part[-1] != a or tuple(previous) != a):
            if len(part) >= 2:
                parts.append(part)
            part = []
        if inside:
            if not part:
                part.append(a)
            if part[-1] != b:
                part.append(b)
        previous = point
    return [np.asarray(part, dtype=float) - [left, top] for part in parts]


def pin_distance(part, pin):
    a, b = part[:-1], part[1:]
    step = b - a
    fraction = np.sum((pin - a) * step, axis=1) / np.maximum(1, np.sum(step * step, axis=1))
    return np.linalg.norm(pin - a - np.clip(fraction, 0, 1)[:, None] * step, axis=1).min()


def choose_track(curves, box, pins, color_mask):
    height = box[3] - box[1]
    picks = []
    for curve in curves:
        parts = clip_track(curve, box)
        if not parts:
            continue
        overlap = sum(np.ptp(part[:, 1]) for part in parts)
        if overlap < min(28, .36 * height):
            continue
        distances = [min(pin_distance(part, [x, y]) for part in parts) for y, x in pins]
        if distances and max(distances) > 10:
            continue
        score = min(1., overlap / height) - .08 * (np.mean(distances) if distances else 0.)
        if color_mask is not None:
            points = np.concatenate(parts)
            x, y = points.astype(int).T
            score += .5 * color_mask[y, x].mean()
        picks.append((score, parts))
    return max(picks, key=lambda pick: pick[0])[1] if picks else []


def local_path(rgb, probability, pins, continuous, color_mask):
    from pylogdigitizer.curve_tracing import trace_track

    if np.count_nonzero(probability >= 38) < 12:
        return []
    gray = rgb.min(axis=2)
    ink = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 23, 10)
    if color_mask is not None:
        probability = np.where(color_mask, probability, probability * .28).astype(np.uint8)
    result = trace_track(
        ink, fy=1, fx=1, max_step=12, min_area=10, cost_mode="blend",
        ml_weight=.78, prob_map=probability.astype(np.float32) / 255,
        anchors_px=pins, seg_weight=5.0 if continuous else 3.0, offscale_cost=None,
    )
    x = np.rint(result["x"]).astype(int).clip(0, probability.shape[1] - 1)
    y = np.rint(result["rows"]).astype(int).clip(0, probability.shape[0] - 1)
    nearby = cv2.dilate(probability, np.ones((3, 5), np.uint8))
    supported = nearby[y, x] >= 38
    boundaries = np.flatnonzero(np.diff(np.r_[False, supported, False]))
    return [
        cv2.approxPolyDP(np.column_stack((x[a:b], y[a:b])).astype(np.float32), .8, False)
        .reshape(-1, 2).astype(float)
        for a, b in zip(boundaries[::2], boundaries[1::2])
        if b - a >= 2 and y[b - 1] > y[a]
    ]


def trace_region(image, context, box, pins, ratio, use_color, continuous, select_color, *, calibrated=False):
    worker, model, predict, lookup = runtime(calibrated)
    scaled = image.resize((round(image.width * ratio), round(image.height * ratio)), Image.Resampling.LANCZOS)
    rgb = np.asarray(scaled)
    scale = np.asarray(scaled.size) / np.asarray(image.size)
    origin = np.asarray(context[:2])
    upper = np.rint((np.asarray(box[:2]) - origin) * scale).astype(int)
    lower = np.rint((np.asarray(box[2:]) - origin) * scale).astype(int)
    left, top, right, bottom = *upper, *lower
    relative_pins = [tuple(((np.asarray(pin) - origin) * scale - upper)[::-1].clip(
        0, [bottom - top - 1, right - left - 1])) for pin in pins]

    base, balanced = predict(rgb, model, worker["TILE"], worker["OVERLAP"])
    if lookup is not None:
        base = lookup[base]
    fused = np.maximum(base, balanced)
    probability = fused[top:bottom, left:right]
    area = rgb[top:bottom, left:right]
    color_mask = None
    if use_color and relative_pins:
        selected, used = select_color(area, probability >= 38, relative_pins)
        if used:
            color_mask = selected.astype(bool)
    curves = worker["decode_arrays"](rgb, fused, "manual_region")
    if lookup is not None:
        from audit_model_agreement import keep_supported_windows
        from audit_trace_jumps import cut_unsupported_jumps

        curves, _ = keep_supported_windows(curves, base, balanced, 89, .5, radius=4)
        curves, _ = cut_unsupported_jumps(curves, fused)
    parts = choose_track(curves, (left, top, right, bottom), relative_pins, color_mask)
    method = "decoder"
    if not parts:
        parts = local_path(area, probability, relative_pins, continuous, color_mask)
        method = "local"
    bounds = np.asarray(box[2:]) - 1
    mapped = []
    for part in parts:
        points = np.rint((part + upper) / scale + origin).astype(int).clip(box[:2], bounds)
        keep = np.r_[True, (np.diff(points, axis=0) != 0).any(axis=1)]
        if keep.sum() >= 2:
            mapped.append(points[keep].tolist())
    return mapped, color_mask is not None, method
