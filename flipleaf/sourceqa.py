"""Original-image checks for glare, acquisition coverage, focus, and powder artifacts."""

from dataclasses import replace

import numpy as np

from . import colour, colour_change, cover, lineaments, objects, optical_quality, patch_grid, quality, reflectance, registration, texture, transects
from .camera import png_buffer
from .spatial import whole_frame
from .values import InputError, mapping, member, point, record_id, value_range


CHECKS = {
    "support polygon": cover.area_ledger,
    "support gaps": cover.survey_gap,
    "powder colour references": cover.classify_cover,
    "focus": quality.focus_grid,
    "flatness": quality.flatness_grid,
    "symmetric illumination": quality.symmetry_check,
    "specular glare": reflectance.glint_map,
    "shadows": reflectance.shadows,
    "lighting gradient": reflectance.glare_gradient,
    "edge scale": optical_quality.inspect_edge,
    "surface noise": texture.surface_roughness,
    "directional scratches": texture.surface_direction,
    "periodic sensor artifact": texture.ripple_spectrum,
    "fine edge density": texture.edge_density,
    "per-cell illumination": patch_grid.patch_consistency,
    "native edges": lineaments.source_edges,
    "edge junctions": lineaments.measured_edge_network,
    "edge prominence": lineaments.survey_distinctness,
    "powder footprints": objects.outlines,
    "supported grain core": objects.footprint_core,
    "native light profile": transects.transect,
    "native section pin": transects.section_pin,
}
PAIRED = {
    "camera repeat registration": registration.registration_report,
    "paired plate luminance": registration.paired_light,
    "camera repeat overlay": registration.overlay_payload,
    "colour cast change": colour_change.matched_lab,
    "edge border shift": transects.boundary_difference,
}
INKS = ([242, 209, 113], [228, 129, 104], [107, 201, 214], [131, 160, 249], [151, 215, 151])
HIGHLIGHTS = ("warm", "cold", "uncertain", "selection", "gaps", "peaks", "core", "edges", "positive", "negative", "candidate")


def plane_bounds(values, use):
    tested = values[use & np.isfinite(values)]
    return np.percentile(tested, (3, 97)).tolist() if tested.size else [0, 1]


def overlay(frame, layers):
    shape = frame.shape
    image = (frame.rgb * .50).astype(np.uint8)
    supported = layers.get("support", frame.valid)
    if supported.shape != shape:
        return None
    known = supported.astype(bool) & frame.valid
    plane = layers.get("main")
    if isinstance(plane, np.ndarray) and plane.shape == shape and not np.issubdtype(plane.dtype, np.bool_):
        low, high = plane_bounds(plane, known)
        scaled = np.nan_to_num(np.clip((plane - low) / max(high - low, .000001), 0, 1))
        rgb = np.stack([55 + scaled * 180, 50 + scaled * 134, 80 + (1 - scaled) * 85], axis=-1)
        image[known] = (image[known] * .35 + rgb[known] * .65).astype(np.uint8)
    for index, name in enumerate(HIGHLIGHTS):
        mask = layers.get(name)
        if not isinstance(mask, np.ndarray) or mask.shape != shape or not np.issubdtype(mask.dtype, np.bool_):
            continue
        selected = mask & known
        tint = np.asarray(INKS[index % len(INKS)], dtype=np.uint8)
        image[selected] = (image[selected] * .45 + tint * .55).astype(np.uint8)
    return png_buffer(np.dstack([image, np.where(frame.valid, 255, 0).astype(np.uint8)]))


def selection_defaults(frame, data):
    chosen = dict(data)
    if "points" not in chosen:
        chosen["points"] = whole_frame(frame.shape)
    return chosen


def settings(frame, scale):
    if scale is None:
        return frame
    use = value_range(scale, "Calibrated native millimetres per pixel", .001, 10)
    return frame.with_measurement(replace(frame.metadata, mm_per_pixel=use))


def run(session, options):
    data = mapping(options, "Camera check")
    candidates = (*CHECKS, *PAIRED, "native colour sample")
    check = member(data.get("check"), candidates, "Camera check")
    origin = record_id(data.get("capture"), "capture")
    record, _, frame = session.store.material(session.module_id, origin)
    raw = mapping(data.get("camera_options") or {}, "Camera-check options")
    frame = settings(frame, data.get("mm_per_pixel"))
    used = selection_defaults(frame, raw)
    comparisons = [record]
    if check == "native colour sample":
        target = point(raw.get("position"), "Native colour sample")
        answer, layers = colour.inspect_point(frame, target[0], target[1], raw.get("radius", 0)), {}
    elif check in PAIRED:
        partner = record_id(data.get("second"), "comparison")
        other, _, frame2 = session.store.material(session.module_id, partner)
        comparisons.append(other)
        answer, layers = PAIRED[check](frame, frame2, used)
    else:
        answer, layers = CHECKS[check](frame, used)
    return {"check": check, "input_files": comparisons, "measurements": answer}, overlay(frame, layers)
