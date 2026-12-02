"""Check paired replacement faces and produce side-by-side physical proof cards."""

from math import hypot

import numpy as np
from PIL import Image,ImageDraw,ImageFont

from .camera import png_buffer
from .metrology import hole_report
from .values import InputError,mapping,record_id,sequence,value_range


def side_thumbnail(asset,size):
    source=Image.fromarray(asset.view.rgb)
    alpha=Image.fromarray((asset.view.valid*255).astype(np.uint8))
    checker=Image.new("RGB",source.size,"#ad8893")
    checker.paste(source,mask=alpha)
    checker.thumbnail(size,Image.Resampling.LANCZOS)
    return checker


def chosen_faces(bench,request):
    data=mapping(request,"Both faces of an actual part")
    leaf=record_id(data.get("leaf"),"physical leaf")
    front=bench.face(leaf,record_id(data.get("front"),"front original"),"top")
    after=bench.face(leaf,record_id(data.get("back"),"back original"),"next-bottom")
    if front.photo["source_sha256"]==after.photo["source_sha256"]:
        raise InputError("Capture each real face independently.")
    return leaf,front,after


def observed_sections(frame,regions):
    use=frame.view.valid
    results=[]
    for shape in regions:
        section=frame.grid.window(shape)
        equipped=use[section]
        results.append({"physical_box_mm":shape,"measured_fraction":round(float(equipped.mean()),5),
                        "covered_samples":int(equipped.sum()),"samples":int(equipped.size)})
    return results


def all_differences(front,back,physical,tolerance):
    left=front["pivots"]
    right=back["pivots"]
    deviations=[]
    for initial,other in zip(left,right,strict=True):
        a,b=initial["measured_centre_mm"],other["measured_centre_mm"]
        if a is None or b is None:
            departure=None
        else:
            expected=(a[0],physical.height_mm-a[1])
            departure=hypot(b[0]-expected[0],b[1]-expected[1])
        status="needs-proof" if departure is None or "needs-proof" in (initial["status"],other["status"]) else (
               "within" if departure<=tolerance else "different")
        deviations.append({"physical_hole":initial["hole"],"front_actual":a,"back_actual":b,
                           "mirrored_axis_departure_mm":round(departure,5) if departure is not None else None,
                           "status":status})
    return deviations


def render(report,first,after):
    picture=Image.new("RGB",(890,485),"#f6ead9")
    brush=ImageDraw.Draw(picture)
    title=ImageFont.load_default(size=27)
    plain=ImageFont.load_default(size=14)
    brush.text((28,19),report["serial"]+" · two faces",font=title,fill="#26383b")
    brush.text((29,60),"These two images are fixed to the same installed physical identity.",font=plain,fill="#654239")
    for x,side,photo in ((28,"Upper face at this stop",first),(470,"Lower face at next stop",after)):
        box=side_thumbnail(photo,(386,232))
        picture.paste(box,(x,106))
        brush.text((x,83),side,font=plain,fill="#26383b")
        lines=f"Observed original coverage: {photo.proof()['support']:.1%}"
        brush.text((x,109+box.height),lines,font=plain,fill="#26383b")
    y=367
    for entry in report["rows"]:
        difference=entry["mirrored_axis_departure_mm"]
        unit="required evidence absent" if difference is None else f"{difference:.2f} mm"
        brush.text((29,y),f"{entry['physical_hole']} pivot · {unit} · {entry['status']}",font=plain,fill="#5d4f47")
        y+=25
    return png_buffer(np.asarray(picture))


def paired(bench,settings):
    data=mapping(settings,"Independent sides of the same physical leaf")
    leaf,front,back=chosen_faces(bench,data)
    tolerance=value_range(data.get("maximum_pair_error_mm",.65),"Allowed observed front/back misalignment",.03,8)
    a=hole_report(bench,front,data.get("hole_measure") or {})[0]
    b=hole_report(bench,back,data.get("hole_measure") or {})[0]
    measured=all_differences(a,b,bench.module,tolerance)
    boxes=sequence(data.get("critical_windows",[]),"Additional observed windows on both faces",0,8)
    windows0,windows1=observed_sections(front,boxes),observed_sections(back,boxes)
    coverage=value_range(data.get("minimum_critical_window_support",.90),"Minimum supported print-critical area",.10,1)
    extra=(unseen for side in (windows0,windows1) for unseen in side if unseen["measured_fraction"]<coverage)
    unseen=list(extra)
    classes={x["status"] for x in measured}
    status="different" if "different" in classes else "needs-proof" if "needs-proof" in classes or unseen else "aligned"
    output={"leaf":leaf,"serial":front.capture.serial,"status":status,"rows":measured,
            "front":front.proof(),"back":back.proof(),"front_windows":windows0,"back_windows":windows1,
            "incomplete_critical_windows":len(unseen),"limit_mm":tolerance}
    return output,render(output,front,back)


def build_inventory(bench,settings):
    requested=mapping(settings,"Module stock readiness")
    photos=bench.store.photos(bench.module_id)
    leaves=bench.store.leaves(bench.module_id)
    allowed=value_range(requested.get("minimum_coverage",.9),"Required registered face coverage",.1,1)
    records=[]
    summary={"ready_fully_registered":0,"holds_missing_face":0,"holds_unregistered":0,"holds_support":0}
    for item in leaves:
        present=[photo for photo in photos if photo["leaf"]==item["id"]]
        choices={side:[photo for photo in present if photo["data"]["side"]==side] for side in ("top","next-bottom")}
        owners={}
        for side,proven in choices.items():
            ledger=[]
            for original in proven:
                current=bench.store.registrations(original["id"])
                level=current[0]["covered_fraction"] if current else None
                ledger.append({"photo":original["id"],"coverage":level,
                               "registered_version":current[0]["id"] if current else None,
                               "readable":level is not None and level>=allowed})
            owners[side]=ledger
        if any(not originals for originals in owners.values()):
            current="holds_missing_face"
        elif any(not any(item["registered_version"] for item in sources) for sources in owners.values()):
            current="holds_unregistered"
        elif any(not any(item["readable"] for item in sources) for sources in owners.values()):
            current="holds_support"
        else:
            current="ready_fully_registered"
        records.append({"id":item["id"],"serial":item["serial"],"state":current,"faces":owners})
        summary[current]+=1
    return {"rows":records,"summary":summary,"observed_leaf_count":len(leaves),
            "physically_required":bench.module.stations,"minimum_coverage":allowed}
