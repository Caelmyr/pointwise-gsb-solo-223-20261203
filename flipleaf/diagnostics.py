"""Expose camera and mechanical diagnostics using known original evidence."""

from dataclasses import dataclass

import numpy as np
from scipy import ndimage as ndi

from . import coherence,collar,contact,fabrication,fit,mechanics,metrology,motion,pairproof,signature,sourceqa,wheelmap,window
from .camera import png_buffer
from .colour import rgb_luma
from .values import InputError,integer,mapping,member,point,record_id,sequence,value_range


@dataclass(frozen=True)
class Result:
    output: dict
    picture: bytes|None=None


def identity(data,name):
    return record_id(data.get(name),name.replace("_"," "))


def native_probe(bench,data):
    return Result(mechanics.native_position(bench,identity(data,"capture"),data.get("position")))


def registered_probe(bench,data):
    return Result(mechanics.photograph_position(bench,identity(data,"capture"),data.get("position")))


def pivots(bench,data):
    return Result(*metrology.hole_report(bench,bench.opened(identity(data,"capture")),data))


def outline(bench,data):
    return Result(*metrology.outline(bench.opened(identity(data,"capture")),data))


def opening(bench,data):
    return Result(*metrology.proof_openings(bench.opened(identity(data,"capture")),data))


def engraving(bench,data):
    return Result(*metrology.engraving(bench.opened(identity(data,"capture")),data))


def frame_counter(bench,data):
    return Result(metrology.read_counter(bench.store,bench.module_id,identity(data,"capture"),data))


def actual_stop(bench,data):
    _,assembled=bench.saved(identity(data,"assembly"))
    station=integer(data.get("station"),"Expected stop count",0,assembled.stations-1)
    return Result(*mechanics.witness_at(bench,assembled,identity(data,"capture"),station,data.get("compare") or {}))


def stop_symbol(bench,data):
    _,assembled=bench.saved(identity(data,"assembly"))
    station=integer(data.get("station"),"Expected stop count",0,assembled.stations-1)
    expected=assembled.image(station)
    answer=mechanics.recognize(bench,expected,data.get("references"),data.get("compare") or {})
    return Result(answer,expected.png())


def timeline(bench,data):
    reading=motion.transition_register(bench,data)
    return Result(reading,motion.timeline_image(reading,bench.module.stations))


def camera_qa(bench,data):
    return Result(*sourceqa.run(bench,data))


def print_plan(bench,data):
    if data.get("assembly"):
        _,physical=bench.saved(identity(data,"assembly"))
        pieces=fabrication.direct(physical,data.get("pieces"))
    else:
        pieces=fabrication.from_art(bench,data)
    options=data.get("printing") or {}
    out=fabrication.placements(bench.module,pieces,options)
    preview=integer(data.get("page",0),"Visible sheet side",0,out["sheet_side_count"]-1)
    return Result(out,fabrication.preview(bench.module,pieces,options,preview))


def face_compare(bench,data):
    first=bench.opened(identity(data,"capture"))
    second=bench.opened(identity(data,"second"))
    return Result(*coherence.appearance(bench,first,second,data))


def seam(bench,data):
    _,installed=bench.saved(identity(data,"assembly"))
    station=integer(data.get("station"),"Physical stop",0,installed.stations-1)
    return Result(*coherence.seam(installed,station,data))


def pallet(bench,data):
    return Result(coherence.pallet_identity(bench,data))


def axis_clearance(bench,data):
    image=bench.opened(identity(data,"capture"))
    if image.capture.kind!="leaf":
        raise InputError("Select a physical leaf for hinge and edge checks.")
    return Result(fit.input_sheet(bench,image,data))


def tongue_profile(bench,data):
    return Result(*fit.inspect_tongue(bench,bench.opened(identity(data,"capture")),data))


def stock_silhouette(bench,data):
    return Result(*fit.inventory_footprint(bench.opened(identity(data,"capture")),data))


def art_wheel(bench,data):
    _,installed=bench.saved(identity(data,"assembly"))
    return Result(wheelmap.labeled(bench,installed,data))


def optical_template(bench,data):
    settings=collar.Collar.read(data,bench.module.stations)
    return Result(settings.geometry(),collar.sheet(settings,"png",data))


def collar_scale(bench,data):
    settings=collar.Collar.read(data,bench.module.stations)
    return Result(collar.compare_measured(settings,data))


def paired_faces(bench,data):
    return Result(*pairproof.paired(bench,data))


def readiness(bench,data):
    return Result(pairproof.build_inventory(bench,data))


def viewing_window(bench,data):
    return Result(*window.evidence(bench,bench.opened(identity(data,"capture")),data))


def repeatedly_viewed(bench,data):
    return Result(window.window_samples(bench,data))


def contact_proof(bench,data):
    _,installed=bench.saved(identity(data,"assembly"))
    return Result(*contact.contact_report(bench,installed,data))


def recognize_half(bench,data):
    return Result(*signature.face(bench,data))


OPERATIONS={
    "half-art":("Identify one physical half from complete art",recognize_half),
    "contacts":("Observed and expected stop contact proof",contact_proof),
    "axis":("Leaf physical fit inspection",axis_clearance),
    "tongue":("Hinge-axis evidence profile",tongue_profile),
    "silhouette":("Backlit width and guide allowance",stock_silhouette),
    "targets":("Stop labels against intended physical order",art_wheel),
    "counter-template":("Cut the actual position collar",optical_template),
    "counter-scale":("Check the printed collar's actual diameters",collar_scale),
    "two-faces":("Two-face proof card and shared hinge",paired_faces),
    "readiness":("Equipment evidence readiness",readiness),
    "window":("Visible installed aperture evidence",viewing_window),
    "window-timeline":("Observed aperture snapshots",repeatedly_viewed),
    "face-compare":("Original-face surface difference",face_compare),
    "seam":("Observe stroke crossing at the installed seam",seam),
    "catalog":("Physical side evidence inventory",pallet),
    "native":("Original pixel and support",native_probe),
    "position":("Registered physical sample",registered_probe),
    "pivot":("Pivot hole fit and centre",pivots),
    "border":("Keep ink clear of cut edge",outline),
    "aperture":("Measured open viewing area",opening),
    "serial":("Serial-mark legibility",engraving),
    "counter":("Physical position counter",frame_counter),
    "witness":("Compare one installed stop",actual_stop),
    "recognize":("Full glyph artwork match",stop_symbol),
    "motion":("Measured wheel timing",timeline),
    "optics":("Original camera diagnostics",camera_qa),
    "print":("Duplex placement proof",print_plan),
}


def evaluate(store,module,data,versions=None):
    values=mapping(data,"Diagnostic settings")
    kind=member(values.get("operation"),OPERATIONS,"Diagnostic operation")
    config=mapping(values.get("options") or {},"Diagnostic options")
    bench=mechanics.Bench(store,module,dict(versions or {}))
    collection=OPERATIONS[kind][1]
    result=collection(bench,config)
    return {"operation":kind,"options":dict(config),"registrations":bench.versions()},result
