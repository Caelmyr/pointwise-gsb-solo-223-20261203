"""Two-wheel announcement handover: an executable control table and real-frame acceptance.

The physical split-flap wheels each advance exactly one stop.  A wheel keeps its
old complete glyph until its own sudden drop, then shows the new glyph.  Only the
complete two-column combinations listed on the work card may ever be publicly
visible; individually legal characters are not enough.  Because the actual drop
latency is only bounded by a millisecond interval, one fixed control table must
be safe for *every* real drop instant still allowed by the work card.

The acceptance never substitutes a planned stop for a missing reading.  Each
frame is read from its own original: the two three-channel stop codes and the
shutter colour code are sampled at the calibrated native pixels, and while the
shutter is open the two complete glyphs are also compared against the retained
real wheel projections.
"""

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .camera import png_buffer
from .colour import rgb_luma
from .values import InputError, integer, mapping, record_id, sequence, text_value, value_range


# --- Synthetic teaching-aid scene geometry (native 819 x 324 PNG) -------------
FRAME_WIDTH = 819
FRAME_HEIGHT = 324
WINDOW_X0 = (40, 425)
WINDOW_Y0 = 28
WINDOW_W = 353
WINDOW_H = 241
CODE_POINTS = ((58, 288), (447, 288))
SHUTTER_POINT = (407, 288)
SHUTTER_CLOSED = (35, 120, 150)
SHUTTER_OPEN = (220, 162, 68)
STOP_CODES = {34: "A", 217: "B"}
CODE_TOLERANCE = 26
COLOUR_TOLERANCE = 34

STRATEGIES = ("full-visible", "covered")


# -----------------------------------------------------------------------------
# Work card
# -----------------------------------------------------------------------------
@dataclass(frozen=True)
class WorkCard:
    title: str
    left_assembly: str
    right_assembly: str
    start_symbol: tuple
    target_symbol: tuple
    approved: tuple
    left_window: tuple
    right_window: tuple
    left_delay: tuple
    right_delay: tuple
    shutter_point: tuple
    shutter_closed: tuple
    shutter_open: tuple
    stop_code_map: tuple
    deadline_ms: float
    max_cover_ms: float

    @classmethod
    def read(cls, body):
        data = mapping(body, "Sign handover work card")
        start = _pair(data.get("start_symbols"), "Start combination")
        target = _pair(data.get("target_symbols"), "Target combination")
        approved_raw = sequence(data.get("approved_combinations"), "Approved visible combinations", 1, 24)
        approved = tuple(_pair(item, "Approved combination") for item in approved_raw)
        if start not in approved:
            raise InputError("The start combination must itself be approved for public display.")
        if target not in approved:
            raise InputError("The target combination must be approved for public display.")
        if len(set(approved)) != len(approved):
            raise InputError("List each approved combination only once.")
        left_delay = _window(data.get("left_delay"), "Left wheel drop interval")
        right_delay = _window(data.get("right_delay"), "Right wheel drop interval")
        deadline = value_range(data.get("deadline_ms"), "Stable announcement deadline", 1, 1e7)
        max_cover = value_range(data.get("max_cover_ms"), "Maximum continuous closed shutter", 1, 1e7)
        if min(left_delay[0], right_delay[0]) < 0:
            raise InputError("Drop latency intervals cannot begin before the start command.")
        left_window = _point(data.get("left_code_point"), "Left stop code point")
        right_window = _point(data.get("right_code_point"), "Right stop code point")
        stop_code_map = _code_map(data.get("stop_code_map"))
        known_symbols = {symbol for _, symbol in stop_code_map}
        for symbol in (*start, *target):
            if symbol not in known_symbols:
                raise InputError(f"Symbol {symbol} has no calibrated three-channel stop code on this work card.")
        return cls(
            text_value(data.get("title", ""), "Handover title", 92),
            record_id(data.get("left_assembly"), "left retained wheel"),
            record_id(data.get("right_assembly"), "right retained wheel"),
            start, target, approved, left_window, right_window, left_delay, right_delay,
            _point(data.get("shutter_point"), "Shutter code point"),
            tuple(integer(v, "Shutter closed colour channel", 0, 255) for v in
                  sequence(data.get("shutter_closed"), "Shutter closed colour", 3, 3)),
            tuple(integer(v, "Shutter open colour channel", 0, 255) for v in
                  sequence(data.get("shutter_open"), "Shutter open colour", 3, 3)),
            stop_code_map, deadline, max_cover,
        )

    @property
    def code_labels(self):
        return {code: symbol for code, symbol in self.stop_code_map}

    def payload(self):
        return {
            "title": self.title, "left_assembly": self.left_assembly, "right_assembly": self.right_assembly,
            "start_symbols": list(self.start_symbol), "target_symbols": list(self.target_symbol),
            "approved_combinations": [list(item) for item in self.approved],
            "left_code_point": list(self.left_window), "right_code_point": list(self.right_window),
            "left_delay": list(self.left_delay), "right_delay": list(self.right_delay),
            "shutter_point": list(self.shutter_point),
            "shutter_closed": list(self.shutter_closed), "shutter_open": list(self.shutter_open),
            "stop_code_map": [[code, symbol] for code, symbol in self.stop_code_map],
            "deadline_ms": self.deadline_ms, "max_cover_ms": self.max_cover_ms,
        }


def _code_map(value):
    if value in (None, ""):
        return tuple(sorted(STOP_CODES.items()))
    entries = sequence(value, "Three-channel stop code map", 1, 24)
    result = []
    for entry in entries:
        pair = sequence(entry, "Stop code entry", 2, 2)
        code = integer(pair[0], "Stop code value", 0, 255)
        symbol = text_value(pair[1], "Stop code symbol", 10)
        result.append((code, symbol))
    codes = [code for code, _ in result]
    if len(set(codes)) != len(codes):
        raise InputError("Each three-channel stop code must map to exactly one symbol.")
    return tuple(sorted(result))


def _pair(value, label):
    items = sequence(value, label, 2, 2)
    symbols = tuple(text_value(item, f"{label} symbol", 10) for item in items)
    return symbols


def _window(value, label):
    items = sequence(value, label, 2, 2)
    low = value_range(items[0], f"{label} lower bound", 0, 1e7)
    high = value_range(items[1], f"{label} upper bound", low, 1e7)
    return low, high


def _point(value, label):
    items = sequence(value, label, 2, 2)
    return tuple(integer(item, label, 0, 4095) for item in items)


# -----------------------------------------------------------------------------
# Control table planning
# -----------------------------------------------------------------------------
def _illegal_between(card):
    """Complete combinations that physically occur during a one-step change but
    are not approved.  Each entry is (first wheel already new, other still old)."""
    left_new = (card.target_symbol[0], card.start_symbol[1])
    right_new = (card.start_symbol[0], card.target_symbol[1])
    illegal = []
    for candidate, lead in ((left_new, "left"), (right_new, "right")):
        if candidate not in card.approved and candidate != card.start_symbol and candidate != card.target_symbol:
            illegal.append((candidate, lead))
    return illegal


def plan_control_table(card):
    """Return the two executable tables, each safe over all allowed drop instants."""
    l0, l1 = card.left_delay
    r0, r1 = card.right_delay
    illegal = _illegal_between(card)
    options = []

    # Strategy 1: never cover.  Delay the other wheel's start command so the
    # wheel whose lone new column would be illegal always drops no later than it.
    full_starts = {"left": 0.0, "right": 0.0}
    full_notes = []
    full_feasible = True
    for combination, lead in illegal:
        other = "right" if lead == "left" else "left"
        own_window = card.left_delay if lead == "left" else card.right_delay
        other_window = card.right_delay if lead == "left" else card.left_delay
        # lead start s_lead, other start s_other. Require for every real drop:
        #   s_lead + own_latest <= s_other + other_earliest
        # hence s_other >= s_lead + own_latest - other_earliest.
        required_delay = own_window[1] - other_window[0]
        if required_delay < 0:
            full_notes.append(
                f"{''.join(combination)} cannot be the first visible new column: "
                f"the {other} wheel already drops late enough without a delay.")
        else:
            full_starts[other] = max(full_starts[other], full_starts[lead] + required_delay)
    full_stable = max(full_starts["left"] + l1, full_starts["right"] + r1)
    full_feasible = full_feasible and full_stable <= card.deadline_ms
    options.append({
        "strategy": "full-visible", "uses_shutter": False,
        "start_commands_ms": {"left": round(full_starts["left"], 4), "right": round(full_starts["right"], 4)},
        "shutter_commands_ms": None,
        "shutter_closed_actual_ms": None, "shutter_open_actual_ms": None,
        "continuous_cover_ms": 0.0,
        "guaranteed_target_visible_ms": round(full_stable, 4),
        "visible_at_all_times": full_feasible,
        "deadline_met": full_stable <= card.deadline_ms,
        "feasible": full_feasible,
        "comparison": "No blind interval; every visible frame carries an approved combination.",
        "notes": full_notes,
    })

    # Strategy 2: one continuous cover spanning the whole uncertain drop region.
    risk_open = min(l0, r0)
    risk_close = max(l1, r1)
    cover_span = risk_close - risk_open
    covered_stable = risk_close
    covered_feasible = cover_span <= card.max_cover_ms and covered_stable <= card.deadline_ms
    options.append({
        "strategy": "covered", "uses_shutter": True,
        "start_commands_ms": {"left": 0.0, "right": 0.0},
        "shutter_commands_ms": {"close": round(risk_open, 4), "open": round(risk_close, 4)},
        "shutter_closed_actual_ms": round(risk_open, 4),
        "shutter_open_actual_ms": round(risk_close, 4),
        "continuous_cover_ms": round(cover_span, 4),
        "guaranteed_target_visible_ms": round(covered_stable, 4),
        "visible_at_all_times": False,
        "deadline_met": covered_stable <= card.deadline_ms,
        "feasible": covered_feasible,
        "comparison": ("The shutter is closed over the entire interval in which either wheel "
                       "could drop; no intermediate combination is ever publicly visible."),
        "notes": [] if covered_feasible else [
            "The required continuous cover exceeds the work card shutter limit or the deadline."],
    })
    return options


def adopt_control_table(card, body):
    data = mapping(body, "Adopted control table")
    strategy = data.get("strategy")
    if strategy not in STRATEGIES:
        raise InputError("Choose the full-visible or covered control table.")
    candidates = {item["strategy"]: item for item in plan_control_table(card)}
    chosen = candidates[strategy]
    if not chosen["feasible"]:
        raise InputError("That control table is not feasible under this work card; it cannot be adopted.")
    return chosen


# -----------------------------------------------------------------------------
# Native frame reading
# -----------------------------------------------------------------------------
def _load_png(store, module, photo_id):
    info, capture, frame = store.material(module, photo_id)
    if frame.shape != (FRAME_HEIGHT, FRAME_WIDTH):
        raise InputError(
            f"Handover frame {info['original_name']} must be a {FRAME_WIDTH}x{FRAME_HEIGHT} native PNG.")
    return info, capture, frame


def _sample_mean(frame, x, y, radius=1):
    rows = slice(max(0, y - radius), min(frame.shape[0], y + radius + 1))
    cols = slice(max(0, x - radius), min(frame.shape[1], x + radius + 1))
    region = frame.rgb[rows, cols]
    valid = frame.valid[rows, cols]
    if not valid.all() or region.size == 0:
        return None
    return tuple(int(round(v)) for v in region.reshape(-1, 3).mean(axis=0))


def read_stop_code(frame, point, labels):
    rgb = _sample_mean(frame, *point)
    if rgb is None:
        return {"point": list(point), "rgb": None, "status": "missing", "symbol": None,
                "reason": "The native code point or its own support mask is not observed."}
    for value, symbol in labels.items():
        target = np.array([value, value, value], dtype=float)
        if np.abs(np.array(rgb, dtype=float) - target).max() <= CODE_TOLERANCE:
            return {"point": list(point), "rgb": list(rgb), "status": "observed",
                    "symbol": symbol, "code": value}
    return {"point": list(point), "rgb": list(rgb), "status": "unrecognized", "symbol": None,
            "reason": "No calibrated stop code matches the native pixels."}


def read_shutter(frame, point, closed, open_):
    rgb = _sample_mean(frame, *point)
    if rgb is None:
        return {"point": list(point), "rgb": None, "state": "missing",
                "reason": "The shutter code point or its own support mask is not observed."}
    d_closed = np.abs(np.array(rgb, dtype=float) - np.array(closed, dtype=float)).max()
    d_open = np.abs(np.array(rgb, dtype=float) - np.array(open_, dtype=float)).max()
    if min(d_closed, d_open) > COLOUR_TOLERANCE:
        return {"point": list(point), "rgb": list(rgb), "state": "unrecognized",
                "reason": "The native shutter pixels match neither the closed nor the open reference."}
    state = "closed" if d_closed <= d_open else "open"
    return {"point": list(point), "rgb": list(rgb), "state": state,
            "distance_closed": round(float(d_closed), 3), "distance_open": round(float(d_open), 3)}


def _window_crop(frame, x0):
    y0 = WINDOW_Y0
    crop = frame.rgb[y0:y0 + WINDOW_H, x0:x0 + WINDOW_W]
    valid = frame.valid[y0:y0 + WINDOW_H, x0:x0 + WINDOW_W]
    return crop, valid


def verify_glyph(bench, installed, station, frame, x0, compare_settings):
    """Compare the complete native window against the retained real wheel stop.

    The retained projection is rendered on the module analysis grid, then
    resampled to the native window rectangle.  The decision uses only pixels
    observed in both the original frame and the retained evidence, so a missing
    support region becomes needs-proof rather than a planned substitution.
    """
    settings = mapping(compare_settings or {}, "Glyph readback settings")
    min_coverage = value_range(settings.get("min_coverage", .85), "Minimum common coverage", .05, 1.)
    difference = value_range(settings.get("difference", .18), "Maximum local luminance error", .005, 1.)
    pixel_limit = value_range(settings.get("pixel_limit", .12), "Maximum mismatching fraction", 0., .8)
    trim = integer(settings.get("trim_px", 6), "Native window trim pixels", 0, WINDOW_H // 4)

    expected = installed.image(station)
    native, native_valid = _window_crop(frame, x0)
    expected_rgb = np.asarray(
        Image.fromarray(expected.rgb).resize((WINDOW_W, WINDOW_H), Image.Resampling.BILINEAR))
    expected_valid = np.asarray(
        Image.fromarray(expected.valid.astype(np.uint8) * 255)
        .resize((WINDOW_W, WINDOW_H), Image.Resampling.NEAREST)) >= 128
    measured = expected_valid & native_valid
    measured[:trim, :] = measured[-trim:, :] = measured[:, :trim] = measured[:, -trim:] = False
    region_size = (WINDOW_W - 2 * trim) * (WINDOW_H - 2 * trim)
    coverage = float(measured.sum()) / region_size
    if coverage < min_coverage:
        status = "needs-proof"
        outliers = mean_error = proportion = None
    else:
        delta = np.abs(rgb_luma(expected_rgb) - rgb_luma(native))
        mismatch = measured & (delta > difference)
        mean_error = round(float(delta[measured].mean()), 5)
        proportion = round(float(mismatch.sum()) / int(measured.sum()), 5)
        status = "different" if proportion > pixel_limit else "matches"
        outliers = int(mismatch.sum())
    return {"status": status, "coverage": round(coverage, 5), "mean_abs_error": mean_error,
            "outlier_fraction": proportion, "outlier_pixels": outliers,
            "retained_station": station, "window_x0": x0}


# -----------------------------------------------------------------------------
# Synthetic frame rendering (teaching aid only)
# -----------------------------------------------------------------------------
def _fitted_letter(label, width, height):
    art = Image.new("RGB", (width, height), "#131919")
    draw = ImageDraw.Draw(art)
    font = ImageFont.load_default(size=int(height * 0.72))
    bounds = draw.textbbox((0, 0), label, font=font)
    at = ((width - (bounds[2] - bounds[0])) / 2 - bounds[0],
          (height - (bounds[3] - bounds[1])) / 2 - bounds[1])
    draw.text(at, label, font=font, fill="#f1e5c7")
    return art


def render_frame(card, left_symbol, right_symbol, shutter_state, projections=None):
    """Build one 819x324 synthetic full-frame PNG from the retained wheel images."""
    canvas = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), "#28363b")
    plot = ImageDraw.Draw(canvas)
    for index, (origin, symbol, station_projection) in enumerate(
            zip(WINDOW_X0, (left_symbol, right_symbol), projections or (None, None))):
        if station_projection is not None:
            panel = Image.fromarray(station_projection.rgb).resize((WINDOW_W, WINDOW_H), Image.Resampling.BILINEAR)
        else:
            panel = _fitted_letter(symbol, WINDOW_W, WINDOW_H)
        canvas.paste(panel, (origin, WINDOW_Y0))
        plot.rectangle((origin - 1, WINDOW_Y0 - 1, origin + WINDOW_W, WINDOW_Y0 + WINDOW_H), outline="#c0d3ce")
    if shutter_state == "closed":
        plot.rectangle((WINDOW_X0[0] - 8, WINDOW_Y0 - 8, WINDOW_X0[1] + WINDOW_W + 8,
                        WINDOW_Y0 + WINDOW_H + 8), fill=SHUTTER_CLOSED)
    plot.text((42, 305), "FLIPLEAF / SYNTHETIC HANDOVER EXERCISE", fill="#daceb1")
    # Three-channel stop codes from the work card's calibrated code map.
    symbol_to_code = {symbol: code for code, symbol in card.code_labels.items()}
    for point, symbol in zip(CODE_POINTS, (left_symbol, right_symbol)):
        value = symbol_to_code[symbol]
        plot.rectangle((point[0] - 5, point[1] - 5, point[0] + 5, point[1] + 5), fill=(value, value, value))
    shutter_rgb = SHUTTER_CLOSED if shutter_state == "closed" else SHUTTER_OPEN
    plot.rectangle((SHUTTER_POINT[0] - 5, SHUTTER_POINT[1] - 5,
                    SHUTTER_POINT[0] + 5, SHUTTER_POINT[1] + 5), fill=shutter_rgb)
    return png_buffer(np.dstack([np.asarray(canvas), np.full((FRAME_HEIGHT, FRAME_WIDTH), 255, np.uint8)]))


# -----------------------------------------------------------------------------
# Acceptance over the actual trigger-clock frame run
# -----------------------------------------------------------------------------
def _wheel_symbols(installed):
    """Map each physical stop to its complete synthesised glyph label."""
    labels = {}
    for station in range(installed.stations):
        facts = installed.image(station).facts()
        labels[station] = facts["joint_symbol"]
    return labels


def accept_run(store, card, adopted, body, left_installed, right_installed, benches):
    data = mapping(body, "Actual handover frame run")
    entries = sequence(data.get("frames"), "Trigger-clock frames", 2, 120)
    left_bench, right_bench = benches
    compare_settings = data.get("compare") or {}
    left_labels = _wheel_symbols(left_installed)
    right_labels = _wheel_symbols(right_installed)
    code_labels = card.code_labels

    seen_photos = set()
    frames = []
    for item in entries:
        row = mapping(item, "Handover frame")
        photo = record_id(row.get("photo"), "handover frame original")
        if photo in seen_photos:
            raise InputError("The same original photograph cannot be listed as two frames.")
        seen_photos.add(photo)
        elapsed = value_range(row.get("elapsed_ms"), "Frame trigger time", 0, 1e7)
        info = store.photo(left_bench.module_id, photo)
        frame_info, capture, frame = _load_png(store, left_bench.module_id, photo)
        left_code = read_stop_code(frame, card.left_window, code_labels)
        right_code = read_stop_code(frame, card.right_window, code_labels)
        shutter = read_shutter(frame, card.shutter_point, card.shutter_closed, card.shutter_open)
        frames.append({"elapsed_ms": elapsed, "photo": photo, "original_name": frame_info["original_name"],
                       "left_code": left_code, "right_code": right_code, "shutter": shutter,
                       "frame": frame, "capture": capture})
    frames.sort(key=lambda item: item["elapsed_ms"])
    if len({item["elapsed_ms"] for item in frames}) != len(frames):
        raise InputError("Each frame needs a distinct trigger-clock timestamp.")

    missing_reads = []
    visible_illegal = []
    glyph_failures = []
    verified_visible = []
    for frame in frames:
        shutter_state = frame["shutter"]["state"]
        combination = None
        if frame["left_code"]["status"] == "observed" and frame["right_code"]["status"] == "observed":
            combination = (frame["left_code"]["symbol"], frame["right_code"]["symbol"])
        elif "missing" in (frame["left_code"]["status"], frame["right_code"]["status"]):
            missing_reads.append({"elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
                                  "reason": "A native stop code is unobserved in this frame."})
        elif "unrecognized" in (frame["left_code"]["status"], frame["right_code"]["status"]):
            missing_reads.append({"elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
                                  "reason": "A native stop code matches no calibrated stop."})
        if shutter_state in ("missing", "unrecognized"):
            missing_reads.append({"elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
                                  "reason": f"Shutter state is {shutter_state}; planned state cannot replace it."})

        if shutter_state == "open":
            if combination is not None and combination not in card.approved:
                visible_illegal.append({"elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
                                        "combination": "".join(combination)})
            if combination is not None:
                left_station = _station_for_symbol(left_labels, combination[0])
                right_station = _station_for_symbol(right_labels, combination[1])
                left_report = verify_glyph(left_bench, left_installed, left_station, frame["frame"],
                                           WINDOW_X0[0], compare_settings)
                right_report = verify_glyph(right_bench, right_installed, right_station, frame["frame"],
                                            WINDOW_X0[1], compare_settings)
                if left_report["status"] == "different" or right_report["status"] == "different":
                    glyph_failures.append({"elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
                                           "left_status": left_report["status"], "right_status": right_report["status"]})
                elif "needs-proof" in (left_report["status"], right_report["status"]):
                    missing_reads.append({"elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
                                          "reason": "Open-shutter complete glyph comparison lacks original support."})
                else:
                    verified_visible.append({"elapsed_ms": frame["elapsed_ms"],
                                             "combination": "".join(combination), "photo": frame["photo"]})

    coverage = _event_coverage(card, adopted, frames)
    first_combination = None
    for frame in frames:
        if (frame["left_code"]["status"] == "observed" and frame["right_code"]["status"] == "observed"
                and frame["shutter"]["state"] == "open"):
            first_combination = frame["left_code"]["symbol"] + frame["right_code"]["symbol"]
            break

    final = frames[-1]
    final_ok = (final["left_code"]["status"] == "observed" and final["right_code"]["status"] == "observed"
                and (final["left_code"]["symbol"], final["right_code"]["symbol"]) == card.target_symbol
                and final["shutter"]["state"] == "open" and final["elapsed_ms"] >= card.deadline_ms)
    if not final_ok:
        missing_reads.append({"elapsed_ms": final["elapsed_ms"], "photo": final["photo"],
                              "reason": "The last frame does not prove the open, on-time stable target combination."})

    if visible_illegal or glyph_failures:
        status = "rejected"
    elif missing_reads or coverage["pending_events"]:
        status = "needs-proof"
    else:
        status = "verified"
    target_first = next((row["elapsed_ms"] for row in verified_visible
                         if row["combination"] == "".join(card.target_symbol)), None)
    return {
        "status": status,
        "first_visible_combination": first_combination,
        "illegal_visible": visible_illegal,
        "glyph_conflicts": glyph_failures,
        "missing_reads": missing_reads,
        "event_coverage": coverage,
        "verified_visible": verified_visible,
        "first_target_visible_ms": target_first,
        "deadline_ms": card.deadline_ms,
        "deadline_met": target_first is not None and target_first <= card.deadline_ms,
        "frame_count": len(frames),
        "timeline": [_frame_summary(frame) for frame in frames],
        "notice": ("First and last frames alone never clear the run: every open-shutter frame is checked for an "
                   "approved complete combination and against the retained real wheel stops."),
    }


def _station_for_symbol(labels, symbol):
    for station, label in labels.items():
        if label == symbol:
            return station
    raise InputError(f"Symbol {symbol} is not produced by the retained real wheel.")


def _frame_summary(frame):
    return {
        "elapsed_ms": frame["elapsed_ms"], "photo": frame["photo"],
        "left_symbol": frame["left_code"]["symbol"], "right_symbol": frame["right_code"]["symbol"],
        "left_code_status": frame["left_code"]["status"], "right_code_status": frame["right_code"]["status"],
        "shutter": frame["shutter"]["state"],
    }


def _event_coverage(card, adopted, frames):
    """Confirm frames actually bracket each wheel drop and each shutter change.

    A drop is proven only when an earlier frame still reads the old stop and a
    later frame reads the new stop for that wheel.  Missing native reads leave
    the event pending rather than guessing from the plan.
    """
    pending = []
    proven = []
    times = [frame["elapsed_ms"] for frame in frames]

    def code_series(side):
        key = "left_code" if side == "left" else "right_code"
        return [(frame["elapsed_ms"], frame[key]) for frame in frames]

    for side, old, new in (("left", card.start_symbol[0], card.target_symbol[0]),
                           ("right", card.start_symbol[1], card.target_symbol[1])):
        series = code_series(side)
        old_seen = [t for t, code in series if code["status"] == "observed" and code["symbol"] == old]
        new_seen = [t for t, code in series if code["status"] == "observed" and code["symbol"] == new]
        if old_seen and new_seen and min(old_seen) < max(new_seen):
            boundary = min(t for t in new_seen)
            proven.append({"event": f"{side}-drop", "bracketed_ms": [max(t for t in old_seen if t < boundary),
                                                                      boundary]})
        else:
            pending.append({"event": f"{side}-drop",
                            "reason": "No frame pair brackets the old-to-new stop from native readings."})

    if adopted["uses_shutter"]:
        states = [(frame["elapsed_ms"], frame["shutter"]["state"]) for frame in frames]
        closed_frames = [t for t, state in states if state == "closed"]
        open_frames = [t for t, state in states if state == "open"]
        if not closed_frames:
            pending.append({"event": "shutter-close",
                            "reason": "No retained frame reads the shutter as closed; the planned cover is unproven."})
        if not open_frames:
            pending.append({"event": "shutter-open",
                            "reason": "No retained frame reads the shutter as open again."})
        if closed_frames:
            # The actual blocked interval is bounded by the last open frame before
            # each continuous closed run and the first open frame after it.  These
            # are the measured outer edges of the calibrated shutter delay; the
            # planned command times are never substituted for missing reads.
            ordered = sorted(states)
            longest_span = 0.0
            index = 0
            while index < len(ordered):
                if ordered[index][1] != "closed":
                    index += 1
                    continue
                start_index = index
                while index < len(ordered) and ordered[index][1] == "closed":
                    index += 1
                open_before = next((t for t, state in reversed(ordered[:start_index]) if state == "open"), None)
                open_after = next((t for t, state in ordered[index:] if state == "open"), None)
                if open_before is None or open_after is None:
                    pending.append({"event": "shutter-cover-bracket",
                                    "reason": "A closed-shutter run needs an open frame on each side to bound the "
                                              "actual blocked interval; a planned time cannot replace the missing read."})
                    continue
                # The cover began after the last open frame and ended by the first
                # open frame, so the frame-to-frame span is the proven outer bound.
                span = open_after - open_before
                longest_span = max(longest_span, span)
                if span > card.max_cover_ms + 1e-6:
                    pending.append({"event": "shutter-cover-duration",
                                    "reason": f"The measured blocked interval is bounded by {open_before:g} and "
                                              f"{open_after:g} ms ({span:g} ms), exceeding the "
                                              f"{card.max_cover_ms:g} ms work card limit."})
            if longest_span:
                proven.append({"event": "shutter-cover", "closed_frames_ms": closed_frames,
                               "measured_cover_outer_bound_ms": round(longest_span, 4)})
    last = times[-1]
    if last < card.deadline_ms:
        pending.append({"event": "deadline-frame",
                        "reason": "No retained frame reaches the stable-announcement deadline."})
    return {"proven_events": proven, "pending_events": pending,
            "span_ms": [min(times), max(times)]}


def wheel_station_image(installed, station):
    return installed.image(station)
