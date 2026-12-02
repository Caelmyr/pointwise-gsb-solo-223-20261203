"""Compare registered face appearance and continuity at the actual installed seam."""

from math import hypot

import numpy as np
from scipy import ndimage as ndi

from .camera import png_buffer
from .colour import rgb_lab,rgb_luma
from .values import InputError, mapping,record_id,sequence,value_range


MINT=(95,158,138)
WARN=(223,119,88)
VOID=(194,153,112)


def comparison_zone(photograph,requested):
    if not requested:
        return np.ones(photograph.view.valid.shape,dtype=bool)
    active=np.zeros(photograph.view.valid.shape,dtype=bool)
    active[photograph.grid.window(requested)]=True
    return active


def difference_appearance(first,second):
    initial=rgb_lab(first.view.rgb)
    actual=rgb_lab(second.view.rgb)
    pixels=np.linalg.norm(actual-initial,axis=2)
    return pixels,actual[:,:,0]-initial[:,:,0]


def touched_coordinates(mask,grid,delta,quantity=15):
    chosen=np.argwhere(mask)
    if not chosen.size:
        return []
    group=delta[tuple(chosen.T)]
    strongest=np.argsort(group)[::-1][:quantity]
    marks=[]
    for index in strongest:
        row,column=chosen[index]
        marks.append({"physical_mm":grid.location(column,row),"delta_e":round(float(group[index]),4)})
    return marks


def appearance(bench,first,second,settings):
    if first.capture.kind!="leaf" or second.capture.kind!="leaf":
        raise InputError("Compare registered solitary face photographs.")
    if first.capture.side!=second.capture.side:
        raise InputError("Use the same mechanical side for a usable finish comparison.")
    data=mapping(settings,"Face difference controls")
    limit=value_range(data.get("delta_e",8),"Maximum local ΔE",.25,120)
    required=value_range(data.get("minimum_coverage",.8),"Minimum same-window coverage",.10,1)
    region=comparison_zone(first,data.get("window"))
    visible=region&first.view.valid&second.view.valid
    distance,shade=difference_appearance(first,second)
    measured=distance[visible]
    off=visible&(distance>=limit)
    neutral=visible&~off
    shown=visible.sum()/max(1,region.sum())
    output={"first":first.proof(),"second":second.proof(),"same_physical_leaf":first.photo["leaf"]==second.photo["leaf"],
            "state":"needs-proof" if shown<required else "changed" if off.any() else "matches",
            "coverage":round(float(shown),5),"measured_samples":int(measured.size),
            "above_threshold_samples":int(off.sum()),"percentiles_delta_e":np.percentile(measured,[10,50,90,99]).round(4).tolist() if measured.size else [],
            "apparent_lightness_change":round(float(np.median(shade[visible])),4) if measured.size else None,
            "strongest_positions":touched_coordinates(off,first.grid,distance)}
    canvas=(first.view.rgb*.38).astype(np.uint8)
    canvas[neutral]=MINT
    canvas[off]=WARN
    canvas[region&~visible]=VOID
    return output,png_buffer(canvas)


def support_scale(module,configuration):
    grid=module.grid("stop")
    length=value_range(configuration.get("adjacent_mm",1.5),"Observed band either side of seam (mm)",
                       max(grid.spacing[1],.25),module.height_mm/4)
    high=value_range(configuration.get("ink_floor",.29),"Measured ink minimum linear luma",.01,.99)
    cover=value_range(configuration.get("required_coverage",.80),"Minimum support for seam coverage",.1,1)
    tolerance=value_range(configuration.get("reference_shift_mm",1.0),"Allowed small lateral stroke shift (mm)",0,module.width_mm/10)
    return grid,length,high,cover,tolerance


def column_samples(mask,examination,light):
    required=int(examination[:,0].sum())
    usable=mask&examination
    n=usable.sum(axis=0)
    actual=light&usable
    valid=n>=required
    observed=np.divide(actual.sum(axis=0),n,out=np.zeros(n.shape,dtype=float),where=n>0)
    return (observed>.50)&valid,valid


def intervals(active,step):
    begin=np.flatnonzero(active & ~np.roll(active,1)).tolist()
    end=np.flatnonzero(active & ~np.roll(active,-1)).tolist()
    if active[0]:
        if not begin or begin[0]!=0:
            begin.insert(0,0)
    if active[-1]:
        if not end or end[-1]!=len(active)-1:
            end.append(len(active)-1)
    return [[round(a*step,4),round(b*step,4)] for a,b in zip(begin,end)]


def offset_map(top,lower,valid,tolerance):
    valid_upper=top&valid
    valid_lower=lower&valid
    d1=ndi.distance_transform_edt(~valid_upper) if valid_upper.any() else np.full(top.shape,np.inf)
    d2=ndi.distance_transform_edt(~valid_lower) if valid_lower.any() else np.full(top.shape,np.inf)
    extra_upper=valid_upper&(d2>tolerance)
    extra_lower=valid_lower&(d1>tolerance)
    return extra_upper,extra_lower


def seam_picture(projection,evaluation):
    shown=projection.rgb.copy()
    grid=projection.grid
    dx,_=grid.spacing
    x,y=grid.physical_grid()
    section=abs(y-grid.height_mm/2)<=evaluation["width_each_mm"]
    red=np.zeros_like(section)
    blue=np.zeros_like(section)
    for a,b in evaluation["unmatched_top_intervals_mm"]+evaluation["unmatched_bottom_intervals_mm"]:
        red|=(x>=a-dx/2)&(x<=b+dx/2)
    for a,b in evaluation["unknown_intervals_mm"]:
        blue|=(x>=a-dx/2)&(x<=b+dx/2)
    shown[section&red]=WARN
    shown[section&blue]=VOID
    return png_buffer(shown)


def seam(installed,station,params):
    configuration=mapping(params,"Seam evidence")
    grid,span,threshold,minimum,tolerance=support_scale(installed.module,configuration)
    photo=installed.image(station)
    x,y=grid.physical_grid()
    height=installed.module.height_mm
    before=(y>=height-span)&(y<height)
    after=(y>=height)&(y<=height+span)
    values=rgb_luma(photo.rgb)>=threshold
    top,known0=column_samples(photo.valid,before,values)
    low,known1=column_samples(photo.valid,after,values)
    complete=known0&known1
    size=grid.spacing[0]
    badA,badB=offset_map(top,low,complete,tolerance/size)
    cover=float(complete.mean())
    verdict="needs-proof" if cover<minimum else "check-stroke" if badA.any() or badB.any() else "aligned"
    paper={"station":station,"status":verdict,"width_each_mm":span,"paired_width_mm":round(cover*grid.width_mm,4),
           "paired_coverage":round(cover,5),"unmatched_top_intervals_mm":intervals(badA,size),
           "unmatched_bottom_intervals_mm":intervals(badB,size),
           "unknown_intervals_mm":intervals(~complete,size),"identity":photo.facts(),
           "permitted_sideways_error_mm":tolerance,"note":"This overlay describes real apparent seam strokes, not the character's intended identity."}
    return paper,seam_picture(photo,paper)


def pallet_identity(bench,settings):
    data=mapping(settings,"Physical face references")
    items=sequence(data.get("photos"),"Selected registered original faces",2,24)
    checks=[]
    for capture in items:
        entry=bench.opened(capture)
        if entry.capture.kind!="leaf":
            raise InputError("Choose stand-alone faces for this leaf comparison.")
        frame=entry.view.valid
        record=entry.proof()
        record["unseen_grid_cells"]=int((~frame).sum())
        record["native_resolution_px"]=entry.registration["source_shape"]
        checks.append(record)
    counts={}
    for row in checks:
        key=(row["physical_leaf"],row["side"])
        counts[key]=counts.get(key,0)+1
    multiple=[{"leaf":key[0],"side":key[1],"registered_alternates":count}
              for key,count in counts.items() if count>1]
    return {"rows":checks,"alternate_sources":multiple,"distinct_face_count":len(counts)}
