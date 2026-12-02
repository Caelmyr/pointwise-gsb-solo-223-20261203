"""Measure portions of a physical viewing window from independent raw images."""

import numpy as np
from scipy import ndimage as ndi

from .camera import png_buffer
from .colour import rgb_luma
from .values import InputError,mapping,record_id,sequence,value_range


def dark_detection(source,configuration):
    code=value_range(configuration.get("shadow_max",.065),"Maximum measured shutter tone",.001,1.)
    selection=configuration.get("scope") or [[0,0],[source.grid.width_mm,source.grid.height_mm]]
    area=source.grid.window(selection)
    actual=np.zeros(source.view.valid.shape,dtype=bool)
    actual[area]=True
    evidence=source.view.valid&actual
    tone=rgb_luma(source.view.rgb)
    dark=(tone<=code)&evidence
    return dark,evidence,actual,code


def component_width(region,raster):
    components,count=ndi.label(region)
    dx,dy=raster.spacing
    checks=[]
    for index,location in enumerate(ndi.find_objects(components),1):
        if location is None:
            continue
        where=components[location]==index
        cell_count=int(where.sum())
        if cell_count<3:
            continue
        rows,columns=location
        lower=raster.location(columns.start,rows.start)
        upper=raster.location(columns.stop-1,rows.stop-1)
        checks.append({"bbox_mm":[lower,upper],"area_mm2":round(cell_count*dx*dy,5),"samples":cell_count})
    return sorted(checks,key=lambda item:-item["samples"])[:45]


def zone_report(photo,dark,evidence,selected,threshold):
    count=int(selected.sum())
    taken=int(evidence.sum())
    dark_count=int(dark.sum())
    fraction=round(dark_count/count,5)
    max_fraction=round((dark_count+count-taken)/count,5)
    entire="dark-evidence" if fraction>=threshold else "has-visible-region" if max_fraction<threshold else "needs-proof"
    return {"observed_dark_fraction_lower":fraction,"dark_fraction_upper":max_fraction,
            "decision":entire,"unknown_cells":count-taken,"evidence_cells":taken,"selected_cells":count,
            "dark_components":component_width(dark,photo.grid)}


def evidence(bench,photo,options):
    settings=mapping(options,"Visible window")
    if photo.capture.kind not in ("stop","motion"):
        raise InputError("Select an image of the assembled viewing aperture.")
    threshold=value_range(settings.get("covered_lower_limit",.97),"Measured dark area needed",.50,1)
    dark,known,selected,level=dark_detection(photo,settings)
    read=zone_report(photo,dark,known,selected,threshold)
    observed=known&~dark
    blocked=selected&~known
    view=photo.view.rgb.copy()
    view[dark]=[105,122,169]
    view[observed]=(view[observed]*.72).astype(np.uint8)
    view[blocked]=[222,172,102]
    return {"source":photo.proof(),"max_dark_linear_luma":level,"area_cutoff":threshold,**read,
            "note":"A dark image alone does not prove a shutter mechanism; record the physical shutter marker independently."},png_buffer(view)


def window_samples(bench,data):
    options=mapping(data,"Separate viewing-window photograph check")
    originals=sequence(options.get("captures"),"Actual window captures",2,15)
    ids=[record_id(key,"photo") for key in originals]
    if len(ids)!=len(set(ids)):
        raise InputError("Select independent acquired photos in this row.")
    rows=[]
    for key in ids:
        photo=bench.opened(key)
        decision,_=evidence(bench,photo,options)
        status=photo.capture.elapsed_ms
        rows.append({"source":photo.proof(),"actual_sample_ms":status,"bounds":[
            decision["observed_dark_fraction_lower"],decision["dark_fraction_upper"]],
            "decision":decision["decision"],"unknown_samples":decision["unknown_cells"]})
    sequence_time=all(row["actual_sample_ms"] is not None for row in rows)
    if sequence_time:
        rows.sort(key=lambda row:row["actual_sample_ms"])
    return {"rows":rows,"chronology_known":sequence_time,
            "distinct_native_photographs":len({note["source"]["source_sha256"] for note in rows})==len(rows)}
