"""Geometric fit inspection for a cut leaf against its actual mechanical envelope."""

from math import hypot
import numpy as np
from PIL import Image,ImageDraw,ImageFont
from scipy import ndimage as ndi

from .camera import png_buffer
from .colour import rgb_luma
from .values import InputError,integer,mapping,point,sequence,value_range


def stock_signature(source,threshold,rule):
    rgb=rgb_luma(source.view.rgb)
    return ((rgb<=threshold) if rule=="dark" else (rgb>=threshold)) & source.view.valid


def largest(mask):
    labels,count=ndi.label(mask)
    if not count:
        return mask.copy()
    total=np.bincount(labels.ravel())[1:]
    index=int(np.argmax(total)+1)
    return labels==index


def longest_run(each,allow):
    boundaries=np.diff(np.concatenate(([False],each,[False])).astype(np.int16))
    groups=list(zip(np.flatnonzero(boundaries==1),np.flatnonzero(boundaries==-1)-1))
    return [(int(a),int(b)) for a,b in groups if b-a+1>=allow]


def thickness_rows(source,body,requested):
    window=source.grid.window(requested)
    view=source.view.valid[window]
    selected=body[window]
    bounds=[]
    offset_x,offset_y=window[1].start,window[0].start
    for row,(reliable,material) in enumerate(zip(view,selected,strict=True)):
        stripes=longest_run(material,2)
        if not stripes:
            continue
        widest=max(stripes,key=lambda stripe:stripe[1]-stripe[0])
        a,b=widest
        complete=(a>0 and b<len(reliable)-1 and reliable[a-1] and reliable[b+1])
        left=source.grid.location(a+offset_x,row+offset_y)
        right=source.grid.location(b+offset_x,row+offset_y)
        bounds.append({"y_mm":left[1],"left_mm":left[0],"right_mm":right[0],
                       "span_mm":round(right[0]-left[0],5),"observed_boundaries":bool(complete)})
    return bounds


def inventory_footprint(source,options):
    detail=mapping(options,"Backlit leaf silhouette")
    order=detail.get("tone","dark")
    if order not in ("dark","light"):
        raise InputError("Choose if darker or brighter pixels represent real leaf stock.")
    level=value_range(detail.get("threshold",.15),"Leaf-stock linear luminance threshold",.01,.98)
    gap=value_range(detail.get("margin_mm",.30),"Required cut clearance",0,20)
    box=sequence(detail.get("window",[[0,0],[source.grid.width_mm,source.grid.height_mm]]),"Search rectangle",2,2)
    clip=source.grid.window(box)
    zone=np.zeros(source.view.valid.shape,dtype=bool)
    zone[clip]=True
    live=zone&source.view.valid
    shape=largest(stock_signature(source,level,order)&zone)
    eval_width=value_range(detail.get("opening_mm",source.grid.width_mm),"Physical gap between guides",1,500)
    permitted=eval_width-2*gap
    if permitted<=0:
        raise InputError("The required side gaps leave no physical room for a leaf.")
    samples=thickness_rows(source,shape,box)
    complete=[entry for entry in samples if entry["observed_boundaries"]]
    widths=[row["span_mm"] for row in complete]
    max_width=max(widths,default=None)
    coverage=float(live.sum()/max(1,zone.sum()))
    if max_width is not None and max_width>permitted:
        status="too-wide"
    elif len(complete) < len(samples) or not complete or coverage<.97:
        status="needs-proof"
    else:
        status="fits-observed-opening"
    canvas=(source.view.rgb*.46).astype(np.uint8)
    canvas[shape]=[115,174,161]
    canvas[zone&~live]=[220,170,100]
    for row in complete:
        if row["span_mm"]<=permitted:
            continue
        y,_=source.grid.index([0,row["y_mm"]])
        canvas[y,shape[y]]=[233,126,111]
    return {"photo":source.proof(),"status":status,"minimum_each_side_mm":gap,"opening_mm":eval_width,
            "width_allowance_mm":round(permitted,5),"maximum_proven_width_mm":max_width,
            "coverage":round(coverage,5),"observed_rows":len(complete),"candidate_rows":len(samples),
            "rows":samples[:450],"note":"Widths describe the supported flat silhouette. They do not model dynamic flexure."},png_buffer(canvas)


def row_samples(source,x,y,count):
    for value in np.linspace(x[0],x[1],count):
        r,c=source.grid.index([value,y])
        evidence=source.view.valid[r,c]
        yield {"x_mm":round(float(value),4),"y_mm":y,"supported":bool(evidence),
               "rgb":source.view.rgb[r,c].tolist() if evidence else None}


def hinge_datum(bench,source,options):
    item=mapping(options,"Hinge axis inspection")
    positions=sequence(item.get("centres"),"Measured hinge marks",2,2)
    observed=[source.grid.limit(pos,"Measured hinge mark") for pos in positions]
    matched=bench.module.holes(source.capture.side)
    dims=source.grid
    shifts=[]
    for ideal,actual in zip(matched,observed,strict=True):
        r,c=dims.index(actual)
        shifts.append({"expected":list(ideal),"actual":list(actual),"source_support":bool(source.view.valid[r,c]),
                       "offset_mm":round(hypot(actual[0]-ideal[0],actual[1]-ideal[1]),4),
                       "native_coordinate":[round(float(source.view.px[r,c]),4),round(float(source.view.py[r,c]),4)]})
    offset=shifts[0]["actual"][1]-shifts[-1]["actual"][1]
    distance=hypot(observed[-1][0]-observed[0][0],observed[-1][1]-observed[0][1])
    proof=all(row["source_support"] for row in shifts)
    first,second=observed
    ordered=first[0]<second[0]
    return {"leaf":source.proof(),"valid_stations":proof and ordered,"marks":shifts,"measured_pitch_mm":round(distance,5),
            "rise_mm":round(offset,5),"nominal_pitch_mm":matched[1][0]-matched[0][0]}


def inspect_tongue(bench,source,parameters):
    data=mapping(parameters,"Hinge-side samples")
    side=source.capture.side
    if source.capture.kind!="leaf":
        raise InputError("Use a stand-alone hinged section.")
    begin,end=bench.module.holes(side)
    y=begin[1]
    count=integer(data.get("stations",32),"Hinge inspection samples",5,120)
    tol=value_range(data.get("calibration_offset",0),"Offset from nominal hinge axis",-10,10)
    sample_y=y+tol
    source.grid.limit([begin[0],sample_y])
    rows=list(row_samples(source,[begin[0],end[0]],sample_y,count))
    result={"photo":source.proof(),"hinge_y_mm":y,"probe_y_mm":round(sample_y,4),"rows":rows,
            "supported_samples":sum(row["supported"] for row in rows),"total":count}
    width=550
    height=105
    image=Image.new("RGB",(width,height),"#26383b")
    overlay=ImageDraw.Draw(image)
    font=ImageFont.load_default(size=13)
    for col,row in enumerate(rows):
        x=18+col*(width-36)/(count-1)
        color=tuple(row["rgb"]) if row["supported"] else (220,155,102)
        overlay.line((x,28,x,70),fill=color,width=max(1,round((width-36)/count)))
    overlay.text((17,9),"Photographed hinge-axis samples",font=font,fill="#fff0d6")
    overlay.text((17,80),f"{result['supported_samples']} of {count} samples present",font=font,fill="#fff0d6")
    return result,png_buffer(np.asarray(image))


def input_sheet(bench,source,options):
    detail=mapping(options,"Print-on-fixture analysis")
    hole_error=value_range(detail.get("hole_allowance_mm",.65),"Print-to-hinge error allowance",.05,5.)
    footprint=inventory_footprint(source,detail)[0]
    axis=hinge_datum(bench,source,detail)
    outside=[mark for mark in axis["marks"] if mark["source_support"] and mark["offset_mm"]>hole_error]
    if outside or footprint["status"]=="too-wide":
        result="different"
    elif not axis["valid_stations"] or footprint["status"]=="needs-proof":
        result="needs-proof"
    else:
        result="within-observed-fit"
    return {"status":result,"contour":footprint,"hinges":axis,"excess_offsets":outside,
            "maximum_hinge_error_mm":hole_error}
