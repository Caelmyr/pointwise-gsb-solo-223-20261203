"""Physical leaf, module, aperture, and mounting conventions."""

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import PurePath

import numpy as np

from .values import InputError, boolean, instant, integer, mapping, member, point, record_id, sequence, text_value, value_range


MAX_MODULES = 48
MAX_LEAVES = 60
MAX_SCANS = 240
MAX_ART = 70
SIDES = ("top", "next-bottom")
SCAN_KINDS = ("leaf", "art", "stop", "motion")
CAMERA_VIEWS = ("upright", "mirror-x", "turn-around")
REGISTRATION = ("projective", "affine")
OBSERVATIONS = ("captured", "wanted")
PAPERS = {"A4": (210., 297.), "Letter": (215.9, 279.4)}
STOCK_SIDES = ("all", "front", "back")


def code(value, name, limit=44):
    value = text_value(value, name, limit)
    if not all(char.isalnum() or char in "-_." for char in value):
        raise InputError(f"{name} allows letters, digits, dots, underscores, and dashes.")
    return value


def basename(value):
    name = text_value(value, "File name", 120)
    if PurePath(name).name != name or "\\" in name or name.startswith("."):
        raise InputError("Choose a file name without directories.")
    return name


def optional(data, name, label, maximum=120):
    return text_value(data.get(name, ""), label, maximum, required=False)


@dataclass(frozen=True)
class Raster:
    width_mm: float
    height_mm: float
    pitch_mm: float

    @property
    def shape(self):
        ny = round(self.height_mm / self.pitch_mm) + 1
        nx = round(self.width_mm / self.pitch_mm) + 1
        return ny, nx

    @property
    def spacing(self):
        ny, nx = self.shape
        return self.width_mm / (nx - 1), self.height_mm / (ny - 1)

    def physical_grid(self):
        ny, nx = self.shape
        return np.meshgrid(np.linspace(0, self.width_mm, nx), np.linspace(0, self.height_mm, ny))

    def limit(self, xy, direction="Physical position"):
        x, y = point(xy, direction)
        if not 0 <= x <= self.width_mm or not 0 <= y <= self.height_mm:
            raise InputError("The marked position is outside this known rectangle.")
        return x, y

    def index(self, xy):
        x, y = self.limit(xy)
        dx, dy = self.spacing
        return round(y / dy), round(x / dx)

    def location(self, column, row):
        p, q = self.spacing
        return [round(column * p, 5), round(row * q, 5)]

    def window(self, selected):
        pair = sequence(selected, "Physical rectangle corners", 2, 2)
        a, b = (self.index(item) for item in pair)
        y0, y1 = sorted((a[0], b[0]))
        x0, x1 = sorted((a[1], b[1]))
        if x0 == x1 or y0 == y1:
            raise InputError("A physical rectangle needs area.")
        return np.s_[y0:y1+1, x0:x1+1]


@dataclass(frozen=True)
class Module:
    name: str
    width_mm: float
    height_mm: float
    stations: int
    pitch_mm: float
    hinge_diameter_mm: float
    hinge_edge_mm: float
    serial: str
    notes: str
    synthetic: bool

    @classmethod
    def read(cls, payload, synthetic=False):
        value = mapping(payload, "Display module")
        w = value_range(value.get("width_mm"), "Leaf width", 18, 260)
        h = value_range(value.get("height_mm"), "Leaf height", 9, 130)
        pitch = value_range(value.get("pitch_mm", .5), "Analysis sampling in millimetres", .17, 3)
        approximate = (round(w/pitch)+1)*(round(2*h/pitch)+1)
        if min(w, h) / pitch < 20 or approximate > 320_000:
            raise InputError("Choose at least 21 samples on each side and at most 320,000 per displayed pair.")
        return cls(text_value(value.get("name", ""), "Module title", 96), w,h,
                   integer(value.get("stations"), "Physical station count", 3, MAX_LEAVES),
                   pitch,value_range(value.get("hinge_diameter_mm",2), "Pivot holes diameter", .5, min(w,h)/4),
                   value_range(value.get("hinge_edge_mm",3), "Pivot centre from machine edges", 1.2, min(w,h)/4),
                   code(value.get("serial", "bench"),"Module serial"),
                   optional(value,"notes","Mechanic comments",440),boolean(synthetic,"Synthetic module flag"))

    def grid(self, kind="leaf"):
        blade = kind == "leaf"
        return Raster(self.width_mm,self.height_mm if blade else self.height_mm*2,self.pitch_mm)

    def holes(self,side="top"):
        e = self.hinge_edge_mm
        y = self.height_mm-e if side=="top" else e
        return [(e,y),(self.width_mm-e,y)]

    def payload(self):
        return asdict(self)


@dataclass(frozen=True)
class Leaf:
    serial: str
    material: str
    thickness_mm: float
    note: str

    @classmethod
    def read(cls, payload):
        data = mapping(payload,"Physical leaf")
        return cls(code(data.get("serial"),"Leaf serial"),optional(data,"material","Leaf material",120),
                   value_range(data.get("thickness_mm",.4),"Leaf thickness",.04,5),
                   optional(data,"note","Leaf condition",370))

    def payload(self):
        return asdict(self)


@dataclass(frozen=True)
class Capture:
    title: str
    kind: str
    serial: str
    side: str | None
    label: str
    station: int | None
    display: str
    camera_view: str
    moment: str
    elapsed_ms: float | None
    notes: str

    @classmethod
    def read(cls,payload,module):
        data = mapping(payload,"Original photo information")
        kind = member(data.get("kind","leaf"),SCAN_KINDS,"Original photo kind")
        side = member(data.get("side"),SIDES,"Physical leaf face") if kind == "leaf" else None
        station = integer(data["station"],"Observed counter station",0,module.stations-1) if (
            kind in ("stop","motion") and data.get("station") not in (None,"")
        ) else None
        label = optional(data,"label","What is printed",10)
        mark = code(data.get("serial","setup"),"Physical leaf or acquisition serial")
        if kind == "art" and not label:
            raise InputError("Enter the complete symbol for this artwork master.")
        start = data.get("moment")
        when = instant(start,"Capture instant").isoformat() if start else ""
        elapsed = value_range(data["elapsed_ms"],"Elapsed cycle milliseconds",0,1e7) if data.get("elapsed_ms") not in (None,"") else None
        return cls(text_value(data.get("title",""),"Original caption",115),kind,mark,side,label,station,
                   optional(data,"display","Original screen or wheel tag",48),
                   member(data.get("camera_view","upright"),CAMERA_VIEWS,"Scanning view"),when,elapsed,
                   optional(data,"notes","Original note",430))

    def payload(self):
        return asdict(self)


@dataclass(frozen=True)
class Tail:
    leaf_id: str
    top_capture: str
    lower_capture: str

    @classmethod
    def read(cls,payload):
        data = mapping(payload,"Assembled leaf")
        return cls(record_id(data.get("leaf_id"),"physical leaf"),
                   record_id(data.get("top_capture"),"top face capture"),
                   record_id(data.get("lower_capture"),"next lower face capture"))

    def payload(self):
        return asdict(self)


@dataclass(frozen=True)
class Assembly:
    title: str
    route: tuple
    zero: int
    window_code: str
    comments: str

    @classmethod
    def read(cls,payload,module):
        raw=mapping(payload,"Ordered assembly")
        entries=sequence(raw.get("route"),"Full wheel order",module.stations,module.stations)
        route=tuple(Tail.read(item) for item in entries)
        if len({row.leaf_id for row in route})!=len(route):
            raise InputError("The same physical leaf cannot occupy two positions in one wheel.")
        return cls(text_value(raw.get("title",""),"Assembly title",92),route,
                   integer(raw.get("zero",0),"Leaf position at the photographed zero",0,module.stations-1),
                   code(raw.get("window_code","bench"),"Physical viewing window"),
                   optional(raw,"comments","Repair note",380))

    def payload(self):
        return {"title":self.title,"route":[item.payload() for item in self.route],"zero":self.zero,
                "window_code":self.window_code,"comments":self.comments}


@dataclass(frozen=True)
class Compare:
    min_coverage: float
    difference: float
    pixel_limit: float
    trim_mm: float
    split_gap_mm: float

    @classmethod
    def read(cls,payload,module):
        data=mapping(payload,"Readback settings")
        return cls(value_range(data.get("min_coverage",.85),"Minimum common coverage",.05,1.),
                   value_range(data.get("difference",.10),"Maximum allowed local luminance error",.005,1.),
                   value_range(data.get("pixel_limit",.035),"Maximum mismatching fraction",0,.8),
                   value_range(data.get("trim_mm",2),"Processing trim",0,min(module.width_mm,module.height_mm)/3),
                   value_range(data.get("split_gap_mm",.6),"Ignored mechanical seam gap",0,module.height_mm/5))

    def payload(self):
        return asdict(self)


@dataclass(frozen=True)
class PrintOptions:
    paper: str
    dpi: int
    margin_mm: float
    gap_mm: float
    printable_scale: float
    flip_type: str

    @classmethod
    def read(cls,payload):
        data=mapping(payload,"Print setup")
        return cls(member(data.get("paper","A4"),PAPERS,"Paper stock"),
                   integer(data.get("dpi",144),"Print DPI",96,270),
                   value_range(data.get("margin_mm",11),"Trim margin",5,35),
                   value_range(data.get("gap_mm",6),"Gap between leaves",3,25),
                   value_range(data.get("printable_scale",1),"Printer adjustment factor",.97,1.03),
                   member(data.get("flip_type","long"),("long","short"),"Duplex flip edge"))

    def payload(self):
        return asdict(self)
