"""Smoke-check the two-wheel sign handover: planning, frames, acceptance, archive."""
import io
import json
import os
from uuid import uuid4
from urllib.request import Request, urlopen

from PIL import Image
import numpy as np

url = os.environ.get("FLIPLEAF_URL", "http://127.0.0.1:20626").rstrip("/")
CODE_POINTS = ((58, 288), (447, 288))
SHUTTER_POINT = (407, 288)


def api(path, data=None, decode=True, raw=False):
    body = None if data is None else json.dumps(data).encode()
    headers = {"Content-Type": "application/json"} if body is not None else {}
    with urlopen(Request(url + path, data=body, headers=headers), timeout=25) as response:
        value = response.read()
    if raw:
        return value
    return json.loads(value) if decode else value


def upload_frame(base, module, png, elapsed):
    boundary = "----flipleaf" + uuid4().hex
    document = json.dumps({"title": f"frame {elapsed}", "kind": "motion",
                           "serial": f"run-{uuid4().hex[:6]}", "station": "",
                           "display": "dual-window", "elapsed_ms": elapsed})
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"\r\n\r\n{document}\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"frame.png\"\r\n"
         "Content-Type: image/png\r\n\r\n").encode(),
        png, f"\r\n--{boundary}--\r\n".encode(),
    ]
    payload = b"".join(parts)
    request = Request(base + f"/api/modules/{module}/photos", data=payload,
                      headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urlopen(request, timeout=25) as response:
        return json.loads(response.read())["photo"]["id"]


def mutate(png, point, colour):
    image = np.array(Image.open(io.BytesIO(png)).convert("RGB"))
    x, y = point
    image[y - 3:y + 4, x - 3:x + 4] = colour
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="PNG")
    return buffer.getvalue()


demo = api("/api/demo-handover", {})
module = demo["id"]
card = demo["work_card"]

# Both candidate tables must plan over the full allowed drop regions.
plan = api(f"/api/modules/{module}/handover/plan", card)["candidates"]
by_strategy = {item["strategy"]: item for item in plan}
assert by_strategy["full-visible"]["feasible"]
assert by_strategy["full-visible"]["start_commands_ms"] == {"left": 0.0, "right": 30.0}
assert by_strategy["covered"]["feasible"]
assert by_strategy["covered"]["continuous_cover_ms"] == 60.0
assert by_strategy["covered"]["guaranteed_target_visible_ms"] < by_strategy[
    "full-visible"]["guaranteed_target_visible_ms"]


def make_handover(strategy):
    body = dict(card)
    body["strategy"] = strategy
    return api(f"/api/modules/{module}/handovers", body)["handover"]["id"]


def render(handover, left, right, shutter):
    return api(f"/api/modules/{module}/handovers/{handover}/frame",
               {"left_symbol": left, "right_symbol": right, "shutter": shutter}, raw=True)


def accept(handover, spec, tamper=None):
    frames = []
    for elapsed, left, right, shutter in spec:
        png = render(handover, left, right, shutter)
        if tamper:
            png = tamper(png, elapsed)
        photo = upload_frame(url, module, png, elapsed)
        frames.append({"elapsed_ms": elapsed, "photo": photo})
    return api(f"/api/modules/{module}/handovers/{handover}/accept",
               {"title": strategy + " run", "frames": frames})["run"]


# Full-visible: right drops first so only the approved AB intermediate appears.
strategy = "full-visible"
handover = make_handover(strategy)
good = accept(handover, [(0, "A", "A", "open"), (90, "A", "B", "open"),
                         (150, "B", "B", "open"), (180, "B", "B", "open")])
assert good["status"] == "verified", good
assert good["first_visible_combination"] == "AA"
assert good["first_target_visible_ms"] <= 180

# Same first and last frames, but an illegal BA in the middle: must be rejected.
bad = accept(handover, [(0, "A", "A", "open"), (95, "B", "A", "open"),
                        (150, "B", "B", "open"), (180, "B", "B", "open")])
assert bad["status"] == "rejected", bad
assert any(item["combination"] == "BA" for item in bad["illegal_visible"])
assert bad["first_visible_combination"] == "AA"

# A native stop code that matches no calibrated stop leaves the run needs-proof.
def kill_code(png, elapsed):
    return mutate(png, CODE_POINTS[0], (255, 0, 255)) if elapsed == 90 else png

unread = accept(handover, [(0, "A", "A", "open"), (90, "A", "B", "open"),
                           (150, "B", "B", "open"), (180, "B", "B", "open")], kill_code)
assert unread["status"] == "needs-proof", unread

# Covered strategy: one continuous shutter cover, target guaranteed earlier.
strategy = "covered"
covered_handover = make_handover(strategy)
covered = accept(covered_handover, [
    (0, "A", "A", "open"), (59, "A", "A", "open"), (60, "A", "A", "closed"),
    (90, "B", "A", "closed"), (120, "B", "B", "open"), (180, "B", "B", "open")])
assert covered["status"] == "verified", covered
assert covered["first_target_visible_ms"] == 120

# Cover longer than the 65 ms work card limit cannot be accepted.
over_cover = accept(covered_handover, [
    (0, "A", "A", "open"), (50, "A", "A", "open"), (55, "A", "A", "closed"),
    (90, "B", "A", "closed"), (125, "B", "B", "open"), (180, "B", "B", "open")])
assert over_cover["status"] == "needs-proof", over_cover
assert any(item["event"] == "shutter-cover-duration" for item in over_cover["event_coverage"]["pending_events"])

archive_zip = api(f"/api/modules/{module}/handovers/{covered_handover}/archive?run={covered['id']}", raw=True)
assert archive_zip[:2] == b"PK" and len(archive_zip) > 1000

print(json.dumps({"module": module, "full_visible": good["status"], "rejected_illegal": bad["status"],
                  "needs_proof": unread["status"], "covered": covered["status"],
                  "over_cover": over_cover["status"], "archive_bytes": len(archive_zip)}))
