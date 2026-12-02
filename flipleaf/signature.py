"""Check one photographed physical half against calibrated complete artwork references."""

import numpy as np

from .camera import png_buffer
from .colour import rgb_luma
from .mechanics import resample_group
from .values import InputError,mapping,record_id,sequence,value_range


def safe_ink(source,min_ink,edge_width):
    x,y=source.grid.physical_grid()
    physical=(x>=edge_width)&(y>=edge_width)&(x<=source.grid.width_mm-edge_width)&(y<=source.grid.height_mm-edge_width)
    return physical,rgb_luma(source.view.rgb)>=min_ink


def rerender(reference,source,material):
    x,y=source.grid.physical_grid()
    shift=source.grid.height_mm if source.capture.side=="next-bottom" else 0
    pixels,supported=resample_group(reference,x,y+shift)
    return rgb_luma(pixels)>=material,supported


def ink_overlaps(section,coverage,expected,actual):
    both=coverage&section
    image1=expected&both
    image2=actual&both
    merged=(image1|image2).sum()
    return {
        "common_support":round(float(both.sum()/max(1,section.sum())),5),
        "mask_iou":round(float((image1&image2).sum()/merged),5) if merged else None,
        "actual_only_cells":int((image1&~image2).sum()),
        "reference_only_cells":int((image2&~image1).sum()),
    },both


def face(bench,data):
    options=mapping(data,"Original face evidence")
    initial=record_id(options.get("capture"),"Physical face photograph")
    project=bench.opened(initial)
    if project.capture.kind!="leaf":
        raise InputError("Choose the actual independent photograph of one half-face.")
    references=sequence(options.get("references"),"Known complete artwork masters",1,22)
    if len(set(references))!=len(references):
        raise InputError("Select each separate artwork master no more than once.")
    minimum=value_range(options.get("minimum_overlap",.75),"Required agreement with one half",.10,1)
    supported=value_range(options.get("minimum_support",.9),"Minimum covered physical half",.10,1)
    minimum_reference=value_range(options.get("minimum_ink",.24),"Minimum visible ink luma",.01,.99)
    edges=value_range(options.get("border",3.),"Ignore physical cut border (mm)",0,min(project.grid.width_mm,project.grid.height_mm)/3)
    territory,measured=safe_ink(project,minimum_reference,edges)
    results=[]
    listed=[]
    for witness in references:
        original=bench.opened(witness)
        if original.capture.kind!="art":
            raise InputError("A reference must have a complete approved artwork, not one isolated half.")
        shape,actual_support=rerender(original,project,minimum_reference)
        compare,shared=ink_overlaps(territory,project.view.valid&actual_support,measured,shape)
        result="matches" if compare["common_support"]>=supported and compare["mask_iou"] is not None and compare["mask_iou"]>=minimum else (
            "needs-proof" if compare["common_support"]<supported or compare["mask_iou"] is None else "different")
        results.append({"label":original.capture.label,"source":original.proof(),"status":result,**compare})
        listed.append((results[-1],shared,shape))
    always=[claim["label"] for claim in results if claim["status"]=="matches"]
    maybe=[claim["label"] for claim in results if claim["status"]=="needs-proof"]
    selected=max(listed,key=lambda participant:participant[0]["mask_iou"] or 0.)
    verified,shared,guide=selected
    picture=(project.view.rgb*.55).astype(np.uint8)
    picture[measured&guide&shared]=[112,177,155]
    picture[(measured^guide)&shared]=[225,113,87]
    picture[territory&~shared]=[222,164,107]
    status="identified" if len(always)==1 and not maybe else "ambiguous" if always or maybe else "not-recognized"
    return {"actual":project.proof(),"rows":results,"status":status,
            "possibilities":always,"needs_evidence":maybe,"overlay_reference":verified["label"],
            "mechanical_side":project.capture.side},png_buffer(picture)
