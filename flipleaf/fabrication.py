"""Generate real-scale duplex sheets from an explicit approved physical order."""

from dataclasses import dataclass
from io import BytesIO
from math import floor

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from .camera import png_buffer
from .domain import PAPERS, PrintOptions
from .mechanics import resample_group
from .values import InputError, integer, mapping, sequence


@dataclass(frozen=True)
class Bounds:
    x: float
    y: float
    w: float
    h: float

    def corners(self):
        return self.x,self.y,self.x+self.w,self.y+self.h


@dataclass(frozen=True)
class LeafPrint:
    index: int
    serial: str
    front: object
    back: object

    def sources(self):
        return {"serial":self.serial,"slot":self.index,"top":self.front.proof(),"next_lower":self.back.proof()}


def requested_positions(installed,raw):
    if raw is None:
        return list(range(installed.stations))
    chosen=[integer(item,"Installed slot",0,installed.stations-1)
            for item in sequence(raw,"Leaves to print",1,installed.stations)]
    if len(set(chosen))!=len(chosen):
        raise InputError("Choose each installed leaf once per batch.")
    return chosen


def direct(installed,requested=None):
    selected=requested_positions(installed,requested)
    return [LeafPrint(index,installed.faces[index][0].capture.serial,*installed.faces[index]) for index in selected]


def authored_artwork(bench,labels,raw):
    if len(labels)!=bench.module.stations:
        raise InputError("Enter one planned symbol for every physical slot.")
    known=mapping(raw,"Registered artwork per symbol")
    views={}
    for label in dict.fromkeys(labels):
        source=bench.opened(known.get(label))
        if source.capture.kind!="art" or source.capture.label!=label:
            raise InputError("The artwork label must agree with its selected registered original.")
        views[label]=source
    return views


@dataclass(frozen=True)
class ArtworkFace:
    source: object
    side: str
    label: str
    module: object

    def pixels(self):
        raster=self.module.grid("leaf")
        x,y=raster.physical_grid()
        shift=self.module.height_mm if self.side=="next-bottom" else 0
        colour,coverage=resample_group(self.source,x,y+shift)
        return colour,coverage

    def proof(self):
        return {"artwork":self.source.proof(),"side":self.side,"label":self.label}


def from_art(bench,requested):
    data=mapping(requested,"Explicit glyph sequence")
    labels=sequence(data.get("labels"),"Counter sequence",bench.module.stations,bench.module.stations)
    if any(not isinstance(x,str) or not x.strip() for x in labels):
        raise InputError("Every target stop needs a named original artwork.")
    originals=authored_artwork(bench,labels,data.get("artwork"))
    pieces=[]
    order=range(len(labels))
    for i in order:
        current=labels[i]
        next_label=labels[(i+1)%len(labels)]
        pieces.append(LeafPrint(i,f"replacement-{i:02d}",ArtworkFace(originals[current],"top",current,bench.module),
                                ArtworkFace(originals[next_label],"next-bottom",next_label,bench.module)))
    return pieces


class Sheet:
    def __init__(self,module,options):
        self.module=module
        self.options=options
        self.w,self.h=PAPERS[options.paper]
        self.w_leaf=module.width_mm*options.printable_scale
        self.h_leaf=module.height_mm*options.printable_scale
        self.usable_top=options.margin_mm+12
        self.usable_width=self.w-2*options.margin_mm
        self.usable_height=self.h-self.usable_top-options.margin_mm-16
        self.count_x=floor((self.usable_width+options.gap_mm)/(self.w_leaf+options.gap_mm))
        self.count_y=floor((self.usable_height+options.gap_mm)/(self.h_leaf+options.gap_mm))
        if not self.count_x or not self.count_y:
            raise InputError("The leaf will not fit on the chosen stock with these real margins.")

    def px(self,physical):
        return round(physical/25.4*self.options.dpi)

    def slots(self,index):
        i,j=index%self.count_x,index//self.count_x
        x=self.options.margin_mm+i*(self.w_leaf+self.options.gap_mm)
        y=self.usable_top+j*(self.h_leaf+self.options.gap_mm)
        return Bounds(x,y,self.w_leaf,self.h_leaf)

    def mirrored(self,normal):
        if self.options.flip_type=="long":
            return Bounds(self.w-normal.x-normal.w,normal.y,normal.w,normal.h)
        return Bounds(normal.x,self.h-normal.y-normal.h,normal.w,normal.h)

    def base(self,page,side,synthetic):
        px=self.px
        output=Image.new("RGB",(px(self.w),px(self.h)),"#ffffff")
        draw=ImageDraw.Draw(output)
        title=ImageFont.load_default(size=max(12,px(4)))
        small=ImageFont.load_default(size=max(8,px(2.6)))
        x=px(self.options.margin_mm)
        y=px(self.options.margin_mm)
        draw.text((x,y),f"FlipLeaf / {side.upper()} / sheet {page+1}",font=title,fill="#223b3d")
        draw.text((x,y+px(6)),"100% scale • pair matching sheet numbers • cut on black border",
                  font=small,fill="#465454")
        from_=(x,px(self.h-self.options.margin_mm-6))
        to_=(from_[0]+px(25),from_[1])
        draw.line((*from_,*to_),fill="#203335",width=max(1,px(.24)))
        draw.text((to_[0]+px(3),to_[1]-px(1.4)),"25 mm ruler",font=small,fill="#465454")
        if synthetic:
            draw.text((x,to_[1]+px(3)),"SYNTHETIC TRAINING ART • NO FIELD MEASUREMENT",font=small,fill="#925530")
        return output,draw,small

    def _pixels(self,source,side):
        if isinstance(source,ArtworkFace):
            rgb,valid=source.pixels()
        else:
            rgb,valid=source.view.rgb,source.view.valid
        if side=="back" and self.options.flip_type=="long":
            rgb=np.flip(rgb,(0,1))
            valid=np.flip(valid,(0,1))
        return rgb,valid

    def holes(self,side):
        actual=self.module.holes("top" if side=="front" else "next-bottom")
        if side=="back" and self.options.flip_type=="long":
            actual=[(self.module.width_mm-x,self.module.height_mm-y) for x,y in actual]
        return actual

    def drawing(self,canvas,draw,small,item,slot,side):
        source = item.front if side=="front" else item.back
        rgb,valid = self._pixels(source,side)
        px=self.px
        scale=self.options.printable_scale
        physical=slot.corners()
        x1,y1,x2,y2=map(px,physical)
        texture=Image.fromarray(rgb.copy())
        texture=texture.resize((max(1,x2-x1),max(1,y2-y1)),Image.Resampling.LANCZOS)
        mask=Image.fromarray((valid*255).astype(np.uint8)).resize(texture.size,Image.Resampling.NEAREST)
        background=Image.new("RGB",texture.size,"#b9a0b5")
        background.paste(texture,mask=mask)
        canvas.paste(background,(x1,y1))
        draw.rectangle((x1,y1,x2,y2),outline="#262b2b",width=max(1,px(.21)))
        for x,y in self.holes(side):
            a,b=px(slot.x+x*scale),px(slot.y+y*scale)
            radius=max(2,px(self.module.hinge_diameter_mm*scale/2))
            draw.ellipse((a-radius,b-radius,a+radius,b+radius),outline="#ffb548",width=max(1,px(.25)))
            draw.line((a-radius*2,b,a+radius*2,b),fill="#ffb548")
        draw.text((x1,y2+px(1)),f"{item.serial} · slot {item.index}",font=small,fill="#223b3d")


def sheets(module,pieces,data):
    options=PrintOptions.read(data)
    page=Sheet(module,options)
    limit=page.count_x*page.count_y
    return page,options,[pieces[x:x+limit] for x in range(0,len(pieces),limit)]


def placements(module,pieces,data):
    style,settings,groups=sheets(module,pieces,data)
    rows=[]
    for page,teeth in enumerate(groups):
        for offset,item in enumerate(teeth):
            original=style.slots(offset)
            back=style.mirrored(original)
            rows.append(item.sources() | {"sheet_index":page+1,
                    "front_rect_mm":original.corners(),"back_rect_mm":back.corners(),
                    "face_rotation_degrees_back_on_sheet":180 if settings.flip_type=="long" else 0})
    return {"settings":settings.payload(),"sheet_side_count":len(groups)*2,"rows":rows,
            "scale_ruler_mm":25,"note":"Magenta on the print means a required original pixel was not observed."}


def paired_pages(module,pieces,settings):
    visual,_,groups=sheets(module,pieces,settings)
    for page,leaves in enumerate(groups):
        for side in ("front","back"):
            drawing,draw,small=visual.base(page,side,module.synthetic)
            for offset,item in enumerate(leaves):
                slot=visual.slots(offset)
                if side=="back":
                    slot=visual.mirrored(slot)
                visual.drawing(drawing,draw,small,item,slot,side)
            yield drawing


def pdf(module,pieces,data):
    options=PrintOptions.read(data)
    _,_,grouped=sheets(module,pieces,data)
    width,height=PAPERS[options.paper]
    pixel_budget=int(width/25.4*options.dpi)*int(height/25.4*options.dpi)*len(grouped)*2
    if pixel_budget>60_000_000:
        raise InputError("Reduce print resolution or print this wheel in smaller leaf batches.")
    pages=list(paired_pages(module,pieces,data))
    packet=BytesIO()
    pages[0].save(packet,"PDF",resolution=options.dpi,save_all=True,append_images=pages[1:])
    return packet.getvalue()


def preview(module,pieces,data,index=0):
    for i,page in enumerate(paired_pages(module,pieces,data)):
        if i==index:
            page.thumbnail((950,950),Image.Resampling.LANCZOS)
            return png_buffer(np.asarray(page))
    raise InputError("There is no selected sheet side at this index.")
