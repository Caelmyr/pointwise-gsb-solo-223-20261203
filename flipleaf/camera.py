"""Rectify a photographed plate and retain native image support."""

from dataclasses import dataclass
from io import BytesIO

import numpy as np
from PIL import Image
from scipy.ndimage import map_coordinates

from .domain import REGISTRATION
from .registration import fit_transform
from .spatial import apply_transform, image_points, polygon_area
from .values import InputError, mapping, member, point, sequence


def normalized(points):
    middle = points.mean(axis=0)
    spread = np.linalg.norm(points - middle, axis=1).mean()
    if spread < 1e-9:
        raise InputError("Registration points must have a measurable spread.")
    factor = np.sqrt(2) / spread
    transform = np.array([[factor, 0, -middle[0] * factor],
                          [0, factor, -middle[1] * factor], [0, 0, 1]])
    return apply_transform(points, transform), transform


def projective_fit(physical, original):
    target, a = normalized(physical)
    camera, b = normalized(original)
    rows = []
    for (x, y), (u, v) in zip(target, camera):
        rows.append([x, y, 1, 0, 0, 0, -x * u, -y * u, -u])
        rows.append([0, 0, 0, x, y, 1, -x * v, -y * v, -v])
    _, singular, coefficients = np.linalg.svd(rows, full_matrices=True)
    if np.linalg.matrix_rank(rows) < 8 or singular[0] / singular[7] > 2500:
        raise InputError("The photographed alignment is insufficient for projective registration.")
    model = np.linalg.inv(b) @ coefficients[-1].reshape(3, 3) @ a
    if np.linalg.det(model) == 0 or abs(model[2, 2]) <= 1e-10:
        raise InputError("This registration cannot represent a physical plate.")
    return model / model[2, 2]


def clockwise_convex(quad):
    differences = np.roll(quad, -1, axis=0) - quad
    after = np.roll(differences, -1, axis=0)
    turn = differences[:, 0] * after[:, 1] - differences[:, 1] * after[:, 0]
    return np.all(turn > 0)


def documented_corners(plate):
    return np.asarray([[0, 0], [plate.width_mm, 0],
                       [plate.width_mm, plate.height_mm], [0, plate.height_mm]], dtype=float)


def validate_view(matrix, plate):
    points = np.vstack([documented_corners(plate), [[plate.width_mm / 2, plate.height_mm / 2]]])
    homogeneous = np.column_stack([points, np.ones(len(points))])
    divisor = homogeneous @ matrix[2]
    if np.any(divisor <= 0.04) or np.max(divisor) / np.min(divisor) > 12:
        raise InputError("A viewpoint this oblique cannot be registered to a reliable plate grid.")
    registered = apply_transform(points[:4], matrix)
    if not clockwise_convex(registered) or abs(polygon_area(registered)) < 32:
        raise InputError("The image implies a flipped or very small physical plate.")


def extra_control(data, frame, plate):
    controls = sequence(data.get("checkpoints", []), "Registration check points", 0, 12)
    original = []
    actual = []
    for source in controls:
        item = mapping(source, "Registration check point")
        xy = point(item.get("physical"), "Physical check point")
        plate.index(xy)
        actual.append(xy)
        original.append(item.get("original"))
    if not controls:
        return np.empty((0, 2)), np.empty((0, 2))
    return np.asarray(actual), image_points(original, frame.shape, "Original check point", 1, 12)


def pixel_locations(physical, matrix):
    x, y = physical
    divider = matrix[2, 0] * x + matrix[2, 1] * y + matrix[2, 2]
    sx = (matrix[0, 0] * x + matrix[0, 1] * y + matrix[0, 2]) / divider
    sy = (matrix[1, 0] * x + matrix[1, 1] * y + matrix[1, 2]) / divider
    return sx, sy


def fit_plate(frame, plate, options):
    data = mapping(options, "Plate registration")
    kind = member(data.get("model", "projective"), REGISTRATION, "Registration model")
    positions = image_points(data.get("corners"), frame.shape, "Photo corner", 4, 4)
    if not clockwise_convex(positions) or abs(polygon_area(positions)) < 64:
        raise InputError("Click upper left, upper right, lower right and lower left around the actual plate.")
    coords = documented_corners(plate)
    physical, original = extra_control(data, frame, plate)
    fit = projective_fit(coords, positions) if kind == "projective" else fit_transform(positions, coords, "affine")[0]
    validate_view(fit, plate)
    predicted = apply_transform(coords, fit)
    residual = np.linalg.norm(predicted - positions, axis=1)
    measured = apply_transform(physical, fit) if len(physical) else np.empty((0, 2))
    controls = [{"physical": p.tolist(), "original": s.tolist(),
                 "estimated_original": np.round(t, 4).tolist(),
                 "error_pixels": round(float(np.linalg.norm(s - t)), 4)}
                for p, s, t in zip(physical, original, measured)]
    transformed = rectify(frame, plate, fit)
    return {
        "model": kind,
        "matrix": np.round(fit, 12).tolist(),
        "corners": positions.tolist(),
        "corner_errors_px": np.round(residual, 4).tolist(),
        "checkpoints": controls,
        "maximum_check_error_px": max((cell["error_pixels"] for cell in controls), default=None),
        "covered_fraction": round(float(transformed.valid.mean()), 5),
        "physical_pitch": list(plate.spacing),
        "raster_shape": list(plate.shape),
    }


@dataclass(frozen=True)
class RegisteredPlate:
    rgb: np.ndarray
    valid: np.ndarray
    px: np.ndarray
    py: np.ndarray

    def photo_png(self):
        coverage = np.where(self.valid, 255, 0).astype(np.uint8)
        pixels = np.dstack([self.rgb, coverage])
        return png_buffer(pixels)

    def support_png(self):
        return png_buffer(np.where(self.valid, 255, 0).astype(np.uint8))


def rectify(frame, plate, transform):
    x, y = pixel_locations(plate.physical_grid(), np.asarray(transform))
    rows, columns = frame.shape
    covered = (x >= -1e-6) & (y >= -1e-6) & (x <= columns - 1 + 1e-6) & (y <= rows - 1 + 1e-6)
    points = np.stack([y.clip(0, rows - 1), x.clip(0, columns - 1)])
    coverage = map_coordinates(frame.valid.astype(float), points, order=1, mode="nearest") >= 1 - 1e-8
    colours = np.stack([
        map_coordinates(frame.rgb[:, :, channel], points, order=1, mode="nearest")
        for channel in range(3)
    ], axis=2)
    good = covered & coverage
    colours[~good] = 0
    return RegisteredPlate(colours, good, x, y)


def png_buffer(array):
    output = BytesIO()
    Image.fromarray(array).save(output, format="PNG")
    return output.getvalue()


def photo_probe(photo, point_value):
    x, y = point(point_value, "Original sample")
    row, column = int(round(y)), int(round(x))
    h, w = photo.shape
    if not 0 <= row < h or not 0 <= column < w:
        raise InputError("This original location is outside the photo.")
    return {"pixel": [column, row], "status": "observed" if photo.valid[row, column] else "unknown",
            "rgb": photo.rgb[row, column].tolist() if photo.valid[row, column] else None}


def plate_probe(plate, registered, location):
    row, col = plate.index(location)
    use = registered.valid[row, col]
    return {"grid_index": [col, row], "mm": plate.location(col, row),
            "source_position": (round(float(registered.px[row, col]), 3), round(float(registered.py[row, col]), 3)),
            "status": "observed" if use else "unknown",
            "rgb": registered.rgb[row, col].tolist() if use else None}


def native_support_photo(frame):
    return png_buffer(np.dstack([frame.rgb, np.where(frame.valid, 255, 0).astype(np.uint8)]))


def thumbnail(registered, maximum=300):
    picture = Image.open(BytesIO(registered.photo_png()))
    picture.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
    target = BytesIO()
    picture.save(target, format="PNG")
    return target.getvalue()
