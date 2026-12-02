"""Read observed mechanical steps and display dwell from actual, ordered camera captures."""

from collections import defaultdict

import numpy as np
from PIL import Image,ImageDraw,ImageFont

from .camera import png_buffer
from .metrology import read_counter
from .values import InputError,mapping,record_id,sequence,value_range


COLORS={"known":"#84bfae","needs-proof":"#efb988","bad-order":"#da7265","documented":"#9aaccb"}


def observation(bench,identity,settings):
    source=bench.opened(identity)
    photo=source.capture
    if photo.kind not in ("stop","motion") or photo.elapsed_ms is None:
        raise InputError("Choose actual installed exposures with a recorded elapsed time.")
    counter=settings.get("counter")
    readout=read_counter(bench.store,bench.module_id,identity,counter) if counter else None
    raw_station=readout["single_station"] if readout else photo.station
    mode="known" if readout and readout["status"]=="ready" else "documented" if raw_station is not None else "needs-proof"
    return {"capture":source.proof(),"elapsed_ms":photo.elapsed_ms,"actual_window":photo.display,
            "measured_station":raw_station,"state":mode,"counter_evidence":readout}


def compare(first,second,stations,maximum_gap):
    a,b=first["measured_station"],second["measured_station"]
    reach=second["elapsed_ms"]-first["elapsed_ms"]
    gap=reach>maximum_gap
    known=a is not None and b is not None
    progress=(b-a)%stations if known else None
    classification="not-observed" if gap or not known else "same-station" if progress==0 else "advanced-one" if progress==1 else "unobserved-steps"
    return {"from":first["capture"]["capture"],"to":second["capture"]["capture"],
            "start_ms":first["elapsed_ms"],"stop_ms":second["elapsed_ms"],"delta_ms":round(reach,4),
            "known_forward_distance_modular_stops":progress,"classification":classification}


def intervals(current,limit):
    if not current:
        return []
    output=[]
    group=[current[0]]
    for item in current[1:]:
        previous=group[-1]
        same=item["measured_station"] is not None and item["measured_station"]==previous["measured_station"]
        within=item["elapsed_ms"]-previous["elapsed_ms"]<=limit
        if not same or not within:
            output.append(group)
            group=[]
        group.append(item)
    return output+[group]


def run(bench,data):
    settings=mapping(data,"Read motion proof")
    source=sequence(settings.get("captures"),"Independent camera exposures",2,40)
    ids=[record_id(ident,"independent capture") for ident in source]
    if len(set(ids))!=len(ids):
        raise InputError("Each entry must be a distinct retained exposure.")
    maximum=value_range(settings.get("maximum_gap_ms",240),"Largest sampled interval",1,200000)
    rows=[observation(bench,ident,settings) for ident in ids]
    rows.sort(key=lambda item:item["elapsed_ms"])
    if len({item["elapsed_ms"] for item in rows})!=len(rows):
        raise InputError("Give each captured frame a distinct hardware-clock acquisition time.")
    if len({item["capture"]["source_sha256"] for item in rows})!=len(rows):
        raise InputError("Copies of the same original cannot prove successive wheel movement.")
    windows={item["actual_window"] for item in rows if item["actual_window"]}
    if len(windows)>1:
        raise InputError("Compare exposures from the same physical viewing window.")
    steps=[compare(a,b,bench.module.stations,maximum) for a,b in zip(rows[:-1],rows[1:])]
    dwell=[]
    for group in intervals(rows,maximum):
        start,stop=group[0],group[-1]
        if start["measured_station"] is None:
            continue
        dwell.append({"station":start["measured_station"],"first_sample_ms":start["elapsed_ms"],
                      "last_sample_ms":stop["elapsed_ms"],"observed_span_ms":round(stop["elapsed_ms"]-start["elapsed_ms"],4),
                      "sample_count":len(group)})
    return {"rows":rows,"step_table":steps,"same_station_samples":dwell,"maximum_gap_ms":maximum,
            "window":next(iter(windows),None),"note":"A modular difference alone does not guarantee a continuous move or hidden skipped stations."}


def timeline_image(result,station_count):
    board=Image.new("RGB",(880,400),"#f5eee0")
    lines=ImageDraw.Draw(board)
    heading=ImageFont.load_default(size=25)
    body=ImageFont.load_default(size=15)
    tiny=ImageFont.load_default(size=13)
    rows=result["rows"]
    left,right=78,842
    top,bottom=86,325
    low,high=rows[0]["elapsed_ms"],rows[-1]["elapsed_ms"]
    horizontal=lambda value:left+(value-low)/(high-low)*(right-left)
    vertical=lambda index:bottom-index*(bottom-top)/max(1,station_count-1)
    lines.text((29,21),"Installed stop observations",font=heading,fill="#28353b")
    lines.text((31,52),"Dots mark actual source acquisition times; gaps remain unknown.",font=body,fill="#51424b")
    lines.rectangle((left,top,right,bottom),fill="#354244",outline="#625859")
    for index in range(station_count):
        if station_count>18 and index%3:
            continue
        height=vertical(index)
        lines.text((29,height-7),str(index),font=tiny,fill="#51424b")
        lines.line((left,height,right,height),fill="#515a59")
    for fraction in np.linspace(0,1,6):
        at=round(low+fraction*(high-low),2)
        x=horizontal(at)
        lines.text((x-13,bottom+10),f"{at:g}",font=tiny,fill="#51424b")
    for record in rows:
        pos=horizontal(record["elapsed_ms"])
        stop=record["measured_station"]
        dot=vertical(stop) if stop is not None else bottom-9
        shades=COLORS[record["state"]]
        lines.ellipse((pos-5,dot-5,pos+5,dot+5),fill=shades,outline="#f8f4df")
    lines.text((380,370),"Elapsed milliseconds",font=body,fill="#51424b")
    return png_buffer(np.asarray(board))


def transition_register(bench,data):
    result=run(bench,data)
    records=defaultdict(list)
    for row in result["step_table"]:
        if row["classification"]!="advanced-one":
            continue
        records[row["known_forward_distance_modular_stops"]].append(row["delta_ms"])
    same=[row["observed_span_ms"] for row in result["same_station_samples"] if row["sample_count"]>=2]
    samples=[v for values in records.values() for v in values]
    flags={"known_advances":len(samples),"median_between_observations_ms":round(float(np.median(samples)),3)
           if samples else None,"largest_seen_same_stop_span_ms":max(same,default=None)}
    return result|{"summary":flags}
