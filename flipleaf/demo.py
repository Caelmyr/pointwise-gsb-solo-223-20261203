"""Synthetic disassembled leaves and independent views from a simulated wheel."""

from io import BytesIO

from PIL import Image,ImageDraw,ImageFont

from . import handover
from .domain import Capture,Leaf,Module
from .mechanics import align,register_retained


WIDTH=88
HEIGHT=30
SCALE=4
X0=40
Y0=28
LABELS=("A","B","C","D","E","F")
COUNTER=((54,290),(94,290),(134,290))
MODULE={"name":"Workshop six-stop wheel · generated","serial":"TRAIN-06",
        "width_mm":WIDTH,"height_mm":HEIGHT,"stations":6,"pitch_mm":.5,
        "hinge_diameter_mm":2.8,"hinge_edge_mm":4,
        "notes":"Generated leaf scans and simulated installed images. No real hardware is claimed."}


def packet(picture):
    target=BytesIO()
    picture.save(target,format="PNG")
    return target.getvalue()


def fitted_letter(label):
    w,h=WIDTH*SCALE+1,HEIGHT*SCALE*2+1
    art=Image.new("RGB",(w,h),"#131919")
    square=ImageDraw.Draw(art)
    font=ImageFont.load_default(size=216)
    bounds=square.textbbox((0,0),label,font=font)
    draw_at=((w-(bounds[2]-bounds[0]))/2-bounds[0],(h-(bounds[3]-bounds[1]))/2-bounds[1])
    square.text(draw_at,label,font=font,fill="#f1e5c7")
    return art


def halves(label,part):
    art=fitted_letter(label)
    seam=HEIGHT*SCALE
    return art.crop((0,0,art.width,seam+1)) if part=="top" else art.crop((0,seam,art.width,art.height))


def join_areas(top,low):
    first,second=halves(top,"top"),halves(low,"next-bottom")
    image=Image.new("RGB",(first.width,first.height+second.height-1))
    image.paste(first,(0,0))
    image.paste(second,(0,first.height-1))
    return image


def photograph(content,tag,station=None,outline=None):
    # Counter is on the fixture, outside the measured installed window.
    canvas=Image.new("RGB",(434,315),"#28363b")
    plot=ImageDraw.Draw(canvas)
    canvas.paste(content,(X0,Y0))
    x1,y1=X0+content.width-1,Y0+content.height-1
    plot.rectangle((X0-1,Y0-1,x1+1,y1+1),outline="#c0d3ce")
    if outline:
        for x,y in outline:
            a,b=X0+round(x*SCALE),Y0+round(y*SCALE)
            plot.ellipse((a-6,b-6,a+6,b+6),fill="#faffef")
    plot.text((42,303),"FLIPLEAF / SYNTHETIC SERVICE EXERCISE",fill="#daceb1")
    plot.text((290,303),tag[:22],fill="#daceb1")
    if station is not None:
        for bit,(x,y) in enumerate(COUNTER):
            value=1&(station>>(2-bit))
            code=221 if value else 32
            plot.rectangle((x-4,y-4,x+4,y+4),fill=(code,)*3)
    return canvas,[[X0,Y0],[x1,Y0],[x1,y1],[X0,y1]]


def support(photo,obscure=False):
    mask=Image.new("L",photo.size,255)
    if obscure:
        surface=ImageDraw.Draw(mask)
        surface.rectangle((X0+70,Y0+45,X0+WIDTH*SCALE-60,Y0+HEIGHT*SCALE),fill=0)
        one,two=COUNTER[0]
        surface.rectangle((one-4,two-4,one+4,two+4),fill=0)
    return packet(mask)


def inserted(store,module,spec,content,options,leaf=None,partial=False,physical_holes=None):
    photograph_image,corners=photograph(content,spec["title"],spec.get("station"),outline=physical_holes)
    capture=Capture.read(spec,options)
    record=store.add_photo(module,capture,packet(photograph_image),support(photograph_image,partial),
                           f"generated-{spec['serial']}-{capture.kind}-{capture.side or 'pair'}.png",leaf)
    source,_,frame=store.material(module,record,options)
    register=align(frame,capture,options,{"corners":corners})
    store.keep_registration(record,register)
    return record


def create(store):
    options=Module.read(MODULE,synthetic=True)
    module=store.add_module(options)
    inventory=[]
    masters={}
    receipts={}
    for i,letter in enumerate(LABELS):
        nxt=LABELS[(i+1)%len(LABELS)]
        serial=f"F{i:02d}"
        leaf=store.add_leaf(module,Leaf.read({"serial":serial,"material":"Generated card stock","thickness_mm":.38}))
        top=inserted(store,module,{"title":f"{serial} · {letter} upper","kind":"leaf","serial":serial,
                     "side":"top","label":letter},halves(letter,"top"),options,leaf,physical_holes=options.holes("top"))
        bottom=inserted(store,module,{"title":f"{serial} · {nxt} following lower","kind":"leaf","serial":serial,
                     "side":"next-bottom","label":nxt},halves(nxt,"next-bottom"),options,leaf,
                     physical_holes=options.holes("next-bottom"))
        inventory.append({"leaf_id":leaf,"top_capture":top,"lower_capture":bottom})
        masters[letter]=inserted(store,module,{"title":f"{letter} target master","kind":"art","serial":f"target-{letter}",
                    "label":letter},fitted_letter(letter),options)
        receipts[str(i)]=inserted(store,module,{"title":f"Stop {i} · real camera simulation","kind":"stop",
                              "serial":f"witness-{i}","station":i,"display":"window-a","elapsed_ms":i*170},
                              fitted_letter(letter),options)
    wrong=inserted(store,module,{"title":"Stop 2 · wrong half","kind":"stop","serial":"wrong-stop",
                     "station":2,"display":"window-a","elapsed_ms":340},join_areas("C","F"),options)
    unknown=inserted(store,module,{"title":"Stop 2 · obstructed window","kind":"stop","serial":"masked-stop",
                     "station":2,"display":"window-a","elapsed_ms":340},fitted_letter("C"),options,partial=True)
    order=register_retained(store,module,{"title":"Registered workshop order","route":inventory,"zero":0,"window_code":"window-a"})
    return {"id":module,"order":order["id"],"masters":masters,"witnesses":receipts,"counter_marks":COUNTER,
            "unknown":unknown,"wrong":wrong,"notice":"All images and stop readings are demonstrative."}


HANDOVER_MODULE={"name":"Two-wheel handover trainer · generated","serial":"TRAIN-HANDOVER",
                 "width_mm":88,"height_mm":60,"stations":6,"pitch_mm":1.0,
                 "hinge_diameter_mm":3.2,"hinge_edge_mm":5,
                 "notes":"Two generated spare six-stop wheels for the sign handover exercise. No real hardware is claimed."}


def _six_stop_wheel(store,module,options,prefix):
    """Build one synthetic six-stop wheel: forward zero shows A, next stop B.

    Six distinct leaves alternate A and B.  A stop shows its current leaf's upper
    half and the previous leaf's lower half, so every stop synthesises one
    complete glyph; advancing one stop moves A to B and back around the cycle.
    """
    glyphs=list(handover.STOP_CODES.values())
    inventory=[]
    for i in range(6):
        letter=glyphs[i%2]
        nxt=glyphs[(i+1)%2]
        serial=f"{prefix}-F{i}"
        leaf=store.add_leaf(module,Leaf.read({"serial":serial,"material":"Generated card stock","thickness_mm":.4}))
        top=inserted(store,module,{"title":f"{serial} · {letter} upper","kind":"leaf","serial":serial,
                     "side":"top","label":letter},halves(letter,"top"),options,leaf,
                     physical_holes=options.holes("top"))
        bottom=inserted(store,module,{"title":f"{serial} · {nxt} following lower","kind":"leaf","serial":serial,
                     "side":"next-bottom","label":nxt},halves(nxt,"next-bottom"),options,leaf,
                     physical_holes=options.holes("next-bottom"))
        inventory.append({"leaf_id":leaf,"top_capture":top,"lower_capture":bottom})
    saved=register_retained(store,module,{"title":f"{prefix} retained spare wheel","route":inventory,
                                          "zero":0,"window_code":f"window-{prefix.lower()}"})
    return saved["id"]


def insert_frame(store,module,png,caption,elapsed,serial):
    """Keep one native 819x324 handover frame as an independent motion original."""
    capture=Capture.read({"title":caption,"kind":"motion","serial":serial,"station":"",
                          "display":"dual-window","elapsed_ms":elapsed},module)
    name=f"{serial}-{int(elapsed)}.png"
    return store.add_photo(module,capture,png,None,name,None)


def create_handover(store):
    """Generate the two spare wheels, their retained orders, and the work card."""
    options=Module.read(HANDOVER_MODULE,synthetic=True)
    module=store.add_module(options)
    left_order=_six_stop_wheel(store,module,options,"L")
    right_order=_six_stop_wheel(store,module,options,"R")
    card={
        "title":"AA to BB handover trainer",
        "left_assembly":left_order,"right_assembly":right_order,
        "start_symbols":["A","A"],"target_symbols":["B","B"],
        "approved_combinations":[["A","A"],["A","B"],["B","B"]],
        "left_code_point":list(handover.CODE_POINTS[0]),"right_code_point":list(handover.CODE_POINTS[1]),
        "left_delay":[60,110],"right_delay":[80,120],
        "shutter_point":list(handover.SHUTTER_POINT),
        "shutter_closed":list(handover.SHUTTER_CLOSED),"shutter_open":list(handover.SHUTTER_OPEN),
        "stop_code_map":[[code,symbol] for code,symbol in sorted(handover.STOP_CODES.items())],
        "deadline_ms":180,"max_cover_ms":65,
    }
    return {"id":module,"left_order":left_order,"right_order":right_order,"work_card":card,
            "notice":"Generated two-wheel trainer; all frames and code readings are demonstrative."}
