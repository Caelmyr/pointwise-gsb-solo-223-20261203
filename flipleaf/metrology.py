"""Measure photographed pivot holes, face evidence, and the installed counter."""

from math import hypot, pi, sqrt

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy import ndimage as ndi

from .camera import png_buffer
from .colour import rgb_luma
from .values import InputError, integer, mapping, point, sequence, value_range


def physical_disk(grid, centre, radius):
    x,y=grid.physical_grid()
    return (x-centre[0])**2+(y-centre[1])**2<=radius**2


def nearest_part(binary,rows,cols):
    labels,n=ndi.label(binary)
    if not n:
        return np.zeros(binary.shape,dtype=bool)
    y,x=np.where(binary)
    closest=np.argmin((y-rows)**2+(x-cols)**2)
    chosen=int(labels[y[closest],x[closest]])
    return labels==chosen


def inspect_hole(source,expected,module,config,tag):
    size=value_range(config.get("search_mm",4),"Hole-search radius",1,module.height_mm/4)
    code=value_range(config.get("minimum_bright",.30),"Minimum transmitted hole luma",.01,.94)
    tolerance=value_range(config.get("centre_tolerance_mm",.7),"Centre tolerance (mm)",.05,8)
    diameter_tol=value_range(config.get("diameter_tolerance_mm",.7),"Diameter tolerance (mm)",.05,8)
    min_cover=value_range(config.get("minimum_support",.80),"Minimum search-area support",.2,1)
    allowed=physical_disk(source.grid,expected,size)
    witnessed=allowed&source.view.valid
    area=int(allowed.sum())
    measured=int(witnessed.sum())
    here=measured/max(1,area)
    row,col=source.grid.index(expected)
    possible=nearest_part((rgb_luma(source.view.rgb)>code)&witnessed,row,col)
    rx,ry=source.grid.spacing
    selection=np.argwhere(possible)
    x=y=diameter=None
    if selection.size:
        y,x=(selection.mean(axis=0)*[ry,rx]).tolist()
        diameter=2*sqrt(selection.shape[0]*rx*ry/pi)
    error=hypot(x-expected[0],y-expected[1]) if x is not None else None
    photo_ok=here>=min_cover and diameter is not None
    status=(
        "within" if photo_ok and error<=tolerance and abs(diameter-module.hinge_diameter_mm)<=diameter_tol
        else "needs-proof" if here<min_cover
        else "not-visible" if diameter is None else "outside"
    )
    return {"hole":tag,"expected_mm":list(expected),"measured_centre_mm":[round(x,4),round(y,4)] if x is not None else None,
            "method":"equivalent-area diameter of the nearest measured bright connected opening",
            "diameter_mm":round(diameter,4) if diameter is not None else None,
            "centre_error_mm":round(error,4) if error is not None else None,
            "supported_fraction":round(here,4),"observed_bright_count":int(selection.shape[0]),"status":status},possible


def hole_report(bench,source,data):
    if source.capture.kind!="leaf":
        raise InputError("Choose a stand-alone leaf photograph for its two pivots.")
    settings=mapping(data,"Pivot readout")
    holes=bench.module.holes(source.capture.side)
    scopes=[inspect_hole(source,place,bench.module,settings,label) for place,label in zip(holes,("left","right"))]
    canvas=(source.view.rgb*.72).astype(np.uint8)
    for _,area in scopes:
        canvas[area]=[244,180,100]
    report={"photo":source.proof(),"pivots":[item for item,_ in scopes],
            "status":"within" if all(value["status"]=="within" for value,_ in scopes) else "inspect"}
    return report,png_buffer(canvas)


def inside_border(source,width):
    dx,dy=source.grid.physical_grid()
    whole=np.minimum.reduce((dx,dy,source.grid.width_mm-dx,source.grid.height_mm-dy))
    return whole<width


def outline(source,settings):
    data=mapping(settings,"Ink edge inspection")
    edge=value_range(data.get("border_mm",2),"Required clear margin",.2,min(source.grid.width_mm,source.grid.height_mm)/3)
    maximum=value_range(data.get("max_ink_luma",.08),"Darkest allowed measured ink",.0,.98)
    mechanism=source.capture.side
    x,y=source.grid.physical_grid()
    rim=inside_border(source,edge)
    keep=source.view.valid
    observed=rim&keep
    ink=(rgb_luma(source.view.rgb)>maximum)&keep
    desired=ink&rim
    low=np.argwhere(desired)
    proof={"side":mechanism,"image_width_mm":source.grid.width_mm,"image_height_mm":source.grid.height_mm,
           "ink_samples":int(ink.sum()),"edge_crossing_samples":int(desired.sum()),
           "unknown_border_samples":int((rim&~observed).sum()),
           "first_edge_examples_mm":[source.grid.location(ix,iy) for iy,ix in low[:25]],
           "photos":source.proof(),
           "status":"outside-edge" if desired.any() else "needs-proof" if (rim&~keep).any() else "clear-border"}
    picture=(source.view.rgb*.7).astype(np.uint8)
    picture[rim&~keep]=[211,157,91]
    picture[desired]=[236,110,94]
    return proof,png_buffer(picture)


def proof_openings(source,options):
    data=mapping(options,"Aperture opening")
    rect=source.grid.window(sequence(data.get("window"),"Observed physical aperture",2,2))
    use=source.view.valid[rect]
    grey=rgb_luma(source.view.rgb)[rect]
    min_luma=value_range(data.get("minimum_light",.26),"Expected backlight level",.03,.99)
    bright=(grey>=min_luma)&use
    dx,dy=source.grid.spacing
    nominal=use.size*dx*dy
    observed=use.sum()*dx*dy
    lower=bright.sum()*dx*dy
    upper=(bright.sum()+(~use).sum())*dx*dy
    box=source.view.rgb.copy()
    box[rect][bright]=[109,202,167]
    box[rect][~use]=[218,159,104]
    return {"source":source.proof(),"aperture_mm2":round(nominal,4),"measured_mm2":round(observed,4),
            "known_open_area_mm2":round(lower,4),"upper_possible_open_area_mm2":round(upper,4),
            "unknown_samples":int((~use).sum())},png_buffer(box)


def raw_mark(frame,xy):
    x,y=point(xy,"Counter sample position")
    col,row=round(x),round(y)
    if not 0<=row<frame.shape[0] or not 0<=col<frame.shape[1]:
        return {"native_pixel":[col,row],"read":None,"source":"outside"}
    if not frame.valid[row,col]:
        return {"native_pixel":[col,row],"read":None,"source":"unknown"}
    return {"native_pixel":[col,row],"read":int(round(float(frame.rgb[row,col].mean()))),"source":"observed"}


def binary_values(raw,low,high):
    if raw is None or low<raw<high:
        return [0,1]
    return [int(raw>=high)]


def possible_numbers(records,short,bright,method):
    values={0}
    for reading in records:
        values={(already<<1)|value for already in values for value in binary_values(reading["read"],short,bright)}
    if method=="binary":
        return sorted(values)
    def gray_convert(number):
        decoded=number
        shift=number
        while shift:
            shift>>=1
            decoded^=shift
        return decoded
    return sorted(gray_convert(value) for value in values)


def read_counter(store,module,photo_id,data):
    fields=mapping(data,"Physical optical counter")
    linear=integer(fields.get("maximum_dark",60),"Highest real dark code",0,220)
    brighter=integer(fields.get("minimum_bright",175),"Lowest real bright code",linear+1,255)
    kind=fields.get("encoding","binary")
    if kind not in ("binary","gray"):
        raise InputError("Choose the bench's binary or Gray-code counter.")
    points=sequence(fields.get("points"),"Counter marks in high-to-low bit order",1,8)
    _,capture,frame=store.material(module,photo_id)
    if capture.kind not in ("stop","motion"):
        raise InputError("Choose an installed-kit witness to read its physical counter.")
    result=[raw_mark(frame,xy) for xy in points]
    states=possible_numbers(result,linear,brighter,kind)
    actual=store.module(module).stations
    valid=[number for number in states if number<actual]
    verdict="ready" if len(valid)==1 and all(item["read"] is not None and not linear<item["read"]<brighter for item in result) else (
        "outside-module" if not valid else "needs-proof")
    return {"status":verdict,"single_station":valid[0] if verdict=="ready" else None,
            "possible_stations":valid,"all_raw_states":states,"marks":result,"encoding":kind}


def engraving(source,probe):
    fields=mapping(probe,"Engraving evidence")
    region=source.grid.window(sequence(fields.get("window"),"Serial reading box",2,2))
    use=source.view.valid[region]
    min_support=value_range(fields.get("minimum_support",.8),"Required serial-box support",.15,1)
    crop=source.view.rgb[region]
    value=rgb_luma(crop)
    tested=value[use]
    confidence=float(use.mean())
    options=[float(np.percentile(tested,p)) for p in (10,50,90)] if tested.size else []
    usable=(confidence>=min_support and len(options)==3 and options[-1]-options[0]>=.09)
    rgba=np.dstack([crop,(use*255).astype(np.uint8)])
    return {"source":source.proof(),"observed_fraction":round(confidence,5),
            "luminance_percentiles":[round(k,5) for k in options],
            "status":"readable-window" if usable else "unclear-window"},png_buffer(rgba)
