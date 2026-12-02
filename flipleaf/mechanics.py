"""Bind actual side photographs to the physical wheel and reconstruct its stops."""

from dataclasses import dataclass

import numpy as np
from scipy.ndimage import map_coordinates

from .camera import RegisteredPlate, fit_plate, photo_probe, png_buffer, rectify
from .colour import rgb_luma
from .domain import Assembly, Compare
from .metrology import read_counter
from .values import InputError, integer, mapping, record_id, sequence, text_value, value_range


@dataclass(frozen=True)
class Source:
    photo: dict
    capture: object
    registration: dict
    view: RegisteredPlate
    grid: object

    def proof(self):
        return {"capture":self.photo["id"],"registration":self.registration["id"],
                "source_sha256":self.photo["source_sha256"],"support_sha256":self.photo["support_sha256"],
                "physical_leaf":self.photo["leaf"],"kind":self.capture.kind,
                "side":self.capture.side,"label":self.capture.label,"serial":self.capture.serial,
                "support":round(float(self.view.valid.mean()),5)}


def align(frame,capture,module,geometry):
    result=fit_plate(frame,module.grid(capture.kind),geometry)
    result["declared_view"]=capture.camera_view
    result["source_shape"]=[frame.shape[1],frame.shape[0]]
    return result


def facing(image, view):
    if view == "mirror-x":
        choice=(slice(None),slice(None,None,-1))
    elif view == "turn-around":
        choice=(slice(None,None,-1),slice(None,None,-1))
    else:
        return image
    return RegisteredPlate(image.rgb[choice],image.valid[choice],image.px[choice],image.py[choice])


class Bench:
    def __init__(self,store,module_id,bindings=None):
        self.store=store
        self.module_id=module_id
        self.module=store.module(module_id)
        self.bindings=bindings or {}
        self.views={}

    def opened(self,photo_id):
        record_id(photo_id,"photo")
        if photo_id not in self.views:
            info,capture,frame=self.store.material(self.module_id,photo_id,self.module)
            register=self.store.registration(photo_id,self.bindings.get(photo_id))
            grid=self.module.grid(capture.kind)
            warp=facing(rectify(frame,grid,register["matrix"]),capture.camera_view)
            self.views[photo_id]=Source(info,capture,register,warp,grid)
        return self.views[photo_id]

    def versions(self):
        return {a:b.registration["id"] for a,b in self.views.items()}

    def face(self,leaf_id,photo,side):
        version=self.opened(photo)
        leaf=self.store.leaf(self.module_id,leaf_id)
        if version.capture.kind!="leaf" or version.capture.side!=side:
            raise InputError(f"{leaf['serial']} must use a registered {side} original.")
        if version.photo["leaf"]!=leaf_id or version.capture.serial!=leaf["serial"]:
            raise InputError("The chosen photograph is not evidence from that physical leaf.")
        return version

    def order(self,document):
        faces=[]
        for item in document.route:
            top=self.face(item.leaf_id,item.top_capture,"top")
            bottom=self.face(item.leaf_id,item.lower_capture,"next-bottom")
            if top.photo["source_sha256"]==bottom.photo["source_sha256"]:
                raise InputError("A physical leaf needs distinct original photographs of its two faces.")
            faces.append((top,bottom))
        return Installed(self.module,document,tuple(faces))

    def saved(self,identity):
        chosen=self.store.assembly(self.module_id,identity,self.module)
        if set(chosen["versions"])-set(self.bindings):
            self.bindings={**chosen["versions"],**self.bindings}
        return chosen,self.order(chosen["data"])


def resample_group(source,target_x,target_y):
    sx,sy=source.grid.spacing
    px=target_x/sx
    py=target_y/sy
    max_row,max_col=np.array(source.view.valid.shape)-1
    if px.size==0:
        return np.empty((*px.shape,3),dtype=np.uint8),np.empty(px.shape,dtype=bool)
    inside=(px>=-1.e-5)&(py>=-1.e-5)&(px<=max_col+1.e-5)&(py<=max_row+1.e-5)
    coordinates=np.stack([py.clip(0,max_row),px.clip(0,max_col)])
    support=map_coordinates(source.view.valid.astype(float),coordinates,order=1,mode="nearest")
    separate=np.stack([
        map_coordinates(source.view.rgb[:,:,i],coordinates,order=1,mode="nearest")
        for i in range(3)
    ],axis=-1)
    seen=inside&(support>=.999999)
    separate[~seen]=0
    return separate,seen


@dataclass(frozen=True)
class Projection:
    rgb: np.ndarray
    valid: np.ndarray
    upper: np.ndarray
    top: Source
    lower: Source
    grid: object

    def png(self):
        return png_buffer(np.dstack([self.rgb,(self.valid*255).astype(np.uint8)]))

    def facts(self):
        a,b=self.upper,~self.upper
        upper_coverage=round(float(self.valid[a].mean()),5)
        lower_coverage=round(float(self.valid[b].mean()),5)
        return {"upper":self.top.proof(),"lower":self.lower.proof(),
                "joint_symbol":self.top.capture.label if self.top.capture.label==self.lower.capture.label else None,
                "known_description":self.top.capture.label!= "" and self.lower.capture.label!="",
                "upper_support":upper_coverage,"lower_support":lower_coverage}


@dataclass(frozen=True)
class Installed:
    module: object
    document: Assembly
    faces: tuple

    @property
    def stations(self):
        return len(self.faces)

    def index(self,stop):
        return (self.document.zero+stop)%self.stations

    def image(self,stop):
        slot=self.index(stop)
        upper=self.faces[slot][0]
        lower=self.faces[(slot-1)%self.stations][1]
        target=self.module.grid("stop")
        x,y=target.physical_grid()
        a=y<self.module.height_mm
        upper_raw,upper_support=resample_group(upper,x[a],y[a])
        lower_raw,lower_support=resample_group(lower,x[~a],y[~a]-self.module.height_mm)
        rgb=np.zeros((*x.shape,3),dtype=np.uint8)
        coverage=np.zeros(x.shape,dtype=bool)
        rgb[a]=upper_raw
        rgb[~a]=lower_raw
        coverage[a]=upper_support
        coverage[~a]=lower_support
        return Projection(rgb,coverage,a,upper,lower,target)

    def synthesis(self):
        readings=[]
        for stop in range(self.stations):
            slot=self.index(stop)
            projection=self.image(stop)
            facts=projection.facts()
            verdict="label-consistent" if facts["joint_symbol"] else "split-symbol" if facts["known_description"] else "label-unconfirmed"
            readings.append({"station":stop,"slot":slot,"window":self.document.window_code,
                             "status":verdict,**facts})
        return {"normal_turn":"one step forward uses the top of this leaf and bottom of the previous one",
                "zero":self.document.zero,"station_count":self.stations,"stops":readings,
                "known_intact":sum(row["status"]=="label-consistent" for row in readings)}


def photograph_position(bench, photo, xy):
    result=bench.opened(photo)
    row,col=result.grid.index(xy)
    observed=result.view.valid[row,col]
    return {"photo":result.proof(),"physical_mm":result.grid.location(col,row),
            "native_pixel":[round(float(result.view.px[row,col]),4),round(float(result.view.py[row,col]),4)],
            "status":"observed" if observed else "unknown","rgb":result.view.rgb[row,col].tolist() if observed else None}


def native_position(bench,photo,xy):
    info,_,raw=bench.store.material(bench.module_id,photo,bench.module)
    return {"capture":info["id"],**photo_probe(raw,xy)}


def physical_region(module,config,which):
    grid=module.grid("stop")
    x,y=grid.physical_grid()
    h=module.height_mm
    return ((x>=config.trim_mm)&(x<=grid.width_mm-config.trim_mm)&(y>=config.trim_mm)&
            (y<=grid.height_mm-config.trim_mm)&(abs(y-h) >= config.split_gap_mm/2)&
            ((y<h) if which=="upper" else (y>=h)))


def shape_compare(reference,witness,config,region):
    region_size=int(region.sum())
    measured=region&reference.valid&witness.valid
    expected=region&reference.valid
    actual=region&witness.valid
    coverage=int(measured.sum())/max(1,region_size)
    delta=np.abs(rgb_luma(reference.rgb)-rgb_luma(witness.rgb))
    if measured.any():
        abs_error=round(float(np.mean(delta[measured])),5)
        outliers=measured&(delta>config.difference)
        proportion=round(float(outliers.sum()/measured.sum()),5)
    else:
        abs_error=proportion=None
        outliers=measured.copy()
    status=("different" if proportion is not None and proportion>config.pixel_limit and coverage>=config.min_coverage
            else "needs-proof" if coverage<config.min_coverage else "matches")
    examples=[]
    coordinates=np.argwhere(outliers)
    for y,x in coordinates[:12]:
        examples.append({"physical_mm":reference.grid.location(int(x),int(y)),
                         "normalized_luminance_error":round(float(delta[y,x]),5)})
    return {"status":status,"coverage":round(coverage,5),"expected_samples":region_size,
            "common_samples":int(measured.sum()),"reference_samples":int(expected.sum()),
            "observed_samples":int(actual.sum()),"mean_abs_error":abs_error,
            "outlier_fraction":proportion,"different_positions":examples},outliers,measured


def compare_projection(expected,another,module,settings):
    config=Compare.read(settings,module)
    panels={}
    patch=(another.rgb*.55).astype(np.uint8)
    need=np.zeros(expected.valid.shape,dtype=bool)
    for item in ("upper","lower"):
        scope=physical_region(module,config,item)
        result,mismatch,proof=shape_compare(expected,another,config,scope)
        panels[item]=result
        patch[proof&~mismatch]=[86,143,125]
        patch[mismatch]=[248,105,88]
        need|=scope&~proof
    patch[need]=[182,147,85]
    report={"parts":panels,"configuration":config.payload(),
            "status":"different" if any(row["status"]=="different" for row in panels.values())
                     else "needs-proof" if any(row["status"]=="needs-proof" for row in panels.values()) else "matches"}
    return report,png_buffer(patch)


@dataclass(frozen=True)
class Comparable:
    rgb: np.ndarray
    valid: np.ndarray
    grid: object


def witness_at(bench,installed,photo,count,config):
    capture=bench.opened(photo)
    if capture.capture.kind not in ("stop","motion"):
        raise InputError("Select an actual installed-kit photo or motion frame.")
    expected=installed.image(count)
    other=Comparable(capture.view.rgb,capture.view.valid,capture.grid)
    details,preview=compare_projection(expected,other,bench.module,config)
    declared=capture.capture.station
    display=capture.capture.display
    identity_check="matches-original-counter" if declared==count and display==installed.document.window_code else (
        "wrong-counter-or-window" if declared is not None and display else "counter-or-window-unrecorded")
    status=details["status"]
    if identity_check=="wrong-counter-or-window":
        status="different"
    elif identity_check=="counter-or-window-unrecorded" and status!="different":
        status="needs-proof"
    return {"actual":capture.proof(),"actual_counter":declared,"actual_window":display,
            "expected_counter":count,"identity_check":identity_check,"expected":expected.facts(),
            **details,"status":status},preview


def recognize(bench,expected,art_candidates,config):
    choices=sequence(art_candidates,"Reference artwork images",1,18)
    results=[]
    used=set()
    for candidate in choices:
        inspected=bench.opened(candidate)
        if inspected.capture.kind!="art":
            raise InputError("Only registered complete artwork can be a reference symbol.")
        if inspected.capture.label in used:
            raise InputError("Select one actual reference master for each symbol.")
        used.add(inspected.capture.label)
        part=Comparable(inspected.view.rgb,inspected.view.valid,inspected.grid)
        comparison,_=compare_projection(expected,part,bench.module,config)
        results.append({"artwork":inspected.proof(),"symbol":inspected.capture.label,**comparison})
    matches=[result["symbol"] for result in results if result["status"]=="matches"]
    return {"possible_symbols":matches,"status":"identified" if len(matches)==1 else "ambiguous" if matches else
            "not-recognized","comparisons":results}


def register_retained(store,module,body):
    bench=Bench(store,module)
    preset=Assembly.read(body,bench.module)
    physical=bench.order(preset)
    identity=store.keep_assembly(module,preset,bench.versions())
    return {"id":identity,"assembly":preset.payload(),"versions":bench.versions(),"synthesis":physical.synthesis()}


def observed_errors(results):
    failures=[]
    for review in results:
        if review["status"]=="matches":
            continue
        partial=[field for field,status in review["parts"].items() if status["status"]!="matches"]
        failures.append({"station":review["expected_counter"],"source":review["actual"]["capture"],
                         "affected_faces":partial,"counter":review["identity_check"],"state":review["status"]})
    return {
        "required_reshoot":[row for row in failures if row["state"]=="needs-proof"],
        "certain_conflict":[row for row in failures if row["state"]=="different"],
        "successful_stops":sum(result["status"]=="matches" for result in results),
    }


def receive_cycle(store,module_id,assembly,body):
    data=mapping(body,"Independent photo run")
    bench=Bench(store,module_id)
    keep,configuration=bench.saved(assembly)
    source=sequence(data.get("frames"),"Independent stop photos",1,configuration.stations)
    unique=set()
    hashes=set()
    retained_hashes={unit.photo["source_sha256"] for pair in configuration.faces for unit in pair}
    results=[]
    for item in source:
        actual=mapping(item,"Independent stopped position")
        stop=integer(actual.get("station"),"Counted stop",0,configuration.stations-1)
        if stop in unique:
            raise InputError("A full-cycle receipt can select only one acquisition for each counted stop.")
        unique.add(stop)
        photo=record_id(actual.get("photo"),"independent original")
        item_hash=bench.store.photo(module_id,photo)["source_sha256"]
        if item_hash in hashes or item_hash in retained_hashes:
            raise InputError("Use distinct original photographs obtained after assembly.")
        hashes.add(item_hash)
        verification,_=witness_at(bench,configuration,photo,stop,data.get("compare") or {})
        if data.get("counter") is not None:
            certificate=read_counter(store,module_id,photo,data["counter"])
            verification["counter_pixels"]=certificate
            if certificate["status"]=="outside-module" or (
                certificate["status"]=="ready" and certificate["single_station"]!=stop
            ):
                verification["status"]="different"
                verification["identity_check"]="counter-not-adopted-station"
            elif certificate["status"]!="ready" and verification["status"]!="different":
                verification["status"]="needs-proof"
                verification["identity_check"]="counter-pixels-insufficient"
        results.append(verification)
    no_photo=sorted(set(range(configuration.stations))-unique)
    classes={row["status"] for row in results}
    status="different" if "different" in classes else "needs-proof" if no_photo or "needs-proof" in classes else "verified"
    title=text_value(data.get("title",""),"Receipt label",94)
    report={"title":title,"status":status,"assembly":keep["id"],"unseen_stops":no_photo,
            "rows":sorted(results,key=lambda item:item["expected_counter"]),
            "affected":observed_errors(results),
            "interpretation":"The expected photo at zero is bound to its own top and previous leaf's lower face."}
    return {"id":store.confirm(assembly,report),**report}
