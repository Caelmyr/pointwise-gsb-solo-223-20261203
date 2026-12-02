"""Service layer for sign handover: planning, frame rendering, acceptance and archives."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from . import archive, demo, handover
from .mechanics import Bench
from .store import digest, pack
from .values import InputError, mapping, record_id, text_value


def _wheels(store, module_id, card):
    left_bench = Bench(store, module_id)
    right_bench = Bench(store, module_id)
    left_record, left_installed = left_bench.saved(card.left_assembly)
    right_record, right_installed = right_bench.saved(card.right_assembly)
    if card.left_assembly == card.right_assembly:
        raise InputError("The two columns need two distinct retained real wheels.")
    return left_bench, right_bench, left_installed, right_installed


def plan(store, module_id, body):
    card = handover.WorkCard.read(body)
    _wheels(store, module_id, card)
    options = handover.plan_control_table(card)
    return card, options


def create_handover(store, module_id, body):
    card = handover.WorkCard.read(body)
    _wheels(store, module_id, card)
    candidates = handover.plan_control_table(card)
    adopted = handover.adopt_control_table(card, body)
    identity = store.keep_handover(module_id, card.payload(), candidates, adopted)
    return {"id": identity, "work_card": card.payload(), "candidates": candidates, "adopted": adopted}


def get_handover(store, module_id, identity):
    record = store.handover(module_id, identity)
    card = handover.WorkCard.read(record["work_card"])
    return record, card


def _station_of_symbol(installed, symbol):
    labels = handover._wheel_symbols(installed)
    for station, label in labels.items():
        if label == symbol:
            return station
    raise InputError(f"The retained wheel does not produce symbol {symbol}.")


def render_synthetic_frame(store, module_id, handover_id, body):
    record, card = get_handover(store, module_id, handover_id)
    data = mapping(body, "Synthetic frame request")
    left_symbol = data.get("left_symbol")
    right_symbol = data.get("right_symbol")
    if not isinstance(left_symbol, str) or not isinstance(right_symbol, str):
        raise InputError("Give the left and right complete symbol for the frame.")
    shutter = data.get("shutter", "open")
    if shutter not in ("open", "closed"):
        raise InputError("Shutter state must be open or closed.")
    left_bench, right_bench, left_installed, right_installed = _wheels(store, module_id, card)
    left_station = _station_of_symbol(left_installed, left_symbol)
    right_station = _station_of_symbol(right_installed, right_symbol)
    projections = (left_installed.image(left_station), right_installed.image(right_station))
    png = handover.render_frame(card, left_symbol, right_symbol, shutter, projections)
    if data.get("keep"):
        elapsed = data.get("elapsed_ms")
        if elapsed is None:
            raise InputError("Give the frame's actual trigger time to keep it.")
        photo_id = demo.insert_frame(
            store, module_id, png,
            f"Handover frame {left_symbol}{right_symbol} · shutter {shutter}",
            float(elapsed), f"handover-{handover_id[:8]}")
        return {"photo": photo_id, "bytes": len(png), "sha256": digest(png)}
    return {"bytes": len(png), "png": png}


def accept(store, module_id, handover_id, body):
    record, card = get_handover(store, module_id, handover_id)
    adopted = record["adopted"]
    left_bench, right_bench, left_installed, right_installed = _wheels(store, module_id, card)
    report = handover.accept_run(
        store, card, adopted, body, left_installed, right_installed, (left_bench, right_bench))
    title = text_value(mapping(body, "Actual handover frame run").get("title", ""), "Run label", 94)
    report["title"] = title
    report["handover"] = handover_id
    report["adopted_strategy"] = adopted["strategy"]
    identity = store.keep_handover_run(handover_id, report)
    return {"id": identity, **report}


def _frame_rows(store, module_id, report):
    rows = []
    for frame in report.get("timeline", []):
        info = store.photo(module_id, frame["photo"], raw=True)
        rows.append({"photo": frame["photo"], "original_name": info["original_name"],
                     "source_sha256": info["source_sha256"], **frame})
    return rows


def archive_bytes(store, module_id, handover_id, run_id=None):
    record, card = get_handover(store, module_id, handover_id)
    runs = store.handover_runs(handover_id)
    chosen = None
    if run_id is not None:
        record_id(run_id, "handover run")
        chosen = next((row for row in runs if row["id"] == run_id), None)
        if chosen is None:
            raise InputError("That acceptance run does not belong to this handover.")
    document = {
        "format": "flipleaf-handover/1", "id": handover_id, "created": record["created"],
        "work_card": record["work_card"], "candidate_control_tables": record["candidates"],
        "adopted_control_table": record["adopted"],
    }
    members = {
        "handover.json": pack(document).encode(),
        "control-table.csv": archive.csv_bytes([
            {"strategy": item["strategy"], "feasible": item["feasible"],
             "left_start_ms": item["start_commands_ms"]["left"],
             "right_start_ms": item["start_commands_ms"]["right"],
             "shutter_close_ms": (item["shutter_commands_ms"] or {}).get("close"),
             "shutter_open_ms": (item["shutter_commands_ms"] or {}).get("open"),
             "continuous_cover_ms": item["continuous_cover_ms"],
             "guaranteed_target_visible_ms": item["guaranteed_target_visible_ms"],
             "visible_at_all_times": item["visible_at_all_times"]}
            for item in record["candidates"]]),
    }
    if chosen is not None:
        members["acceptance.json"] = pack(chosen).encode()
        members["frame-timeline.csv"] = archive.csv_bytes(_frame_rows(store, module_id, chosen))
        seen = set()
        for frame in chosen.get("timeline", []):
            photo = frame["photo"]
            if photo in seen:
                continue
            seen.add(photo)
            info = store.photo(module_id, photo, raw=True)
            members[f"frames/{photo}.png"] = info["original"]
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=3) as packet:
        for name, content in sorted(members.items()):
            packet.writestr(name, content)
        listing = {name: {"sha256": digest(raw), "bytes": len(raw)} for name, raw in sorted(members.items())}
        packet.writestr("manifest.json", pack({"format": "flipleaf-handover/1", "record": handover_id,
                                               "members": listing}))
    return output.getvalue()
