"""Create a dimensioned registration collar for the real wheel counter."""

from dataclasses import asdict,dataclass
from io import BytesIO
from math import ceil,cos,log2,pi,sin

import numpy as np
from PIL import Image,ImageDraw,ImageFont

from .camera import png_buffer
from .values import InputError,integer,mapping,member,value_range




@dataclass(frozen=True)
class Collar:
    stations: int
    inner_radius: float
    outer_radius: float
    width_mm: float
    stroke_mm: float
    start_deg: float
    encoding: str
    clockwise: bool

    @classmethod
    def read(cls,options,stations):
        data=mapping(options,"Physical wheel collar")
        small=value_range(data.get("inner_radius_mm",19),"Inner collar radius",5,100)
        large=value_range(data.get("outer_radius_mm",34),"Outer collar radius",small+3,118)
        ring=large-small
        bits=ceil(log2(stations))
        width=ring/bits
        marker=value_range(data.get("stroke_mm",.45),"Mechanical line width",.15,min(width/2,2))
        direction=member(data.get("direction","clockwise"),("clockwise","counterclockwise"),"Wheel direction")
        return cls(stations,small,large,width,marker,value_range(data.get("start_deg",-90),"Physical zero angle",-360,360),
                   member(data.get("encoding","binary"),("binary","gray"),"Counter encoding"),direction=="clockwise")

    @property
    def bit_count(self):
        return ceil(log2(self.stations))

    @property
    def page(self):
        return (self.outer_radius+12)*2

    def angle(self,station):
        return self.start_deg/180*pi + (1 if self.clockwise else -1)*station*2*pi/self.stations

    def bit(self,station):
        position=station^(station>>1) if self.encoding=="gray" else station
        return [(position>>(self.bit_count-a-1))&1 for a in range(self.bit_count)]

    def locate(self,radius,angle):
        mid=self.page/2
        return mid+radius*cos(angle),mid+radius*sin(angle)

    def geometry(self):
        points=[]
        for index in range(self.stations):
            theta=self.angle(index)
            radii=[self.inner_radius +(col+.5)*self.width_mm for col in range(self.bit_count)]
            positions=[self.locate(radius,theta) for radius in radii]
            points.append({"station":index,"angle_deg":round(theta*180/pi,4),"counter_bits":self.bit(index),
                           "centres_mm":[[round(x,4),round(y,4)] for x,y in positions]})
        return {"settings":asdict(self),"bit_count":self.bit_count,"page_width_mm":self.page,"rows":points,
                "convention":"Opaque is binary zero. Use light through the open centres for one."}


def ring_edges(colour,shape,radius,outline,width):
    x,y=shape
    colour.ellipse((x-radius,y-radius,x+radius,y+radius),outline=outline,width=width)


def proof_image(board,dpi=180):
    unit=dpi/25.4
    side=round(board.page*unit)
    page=Image.new("RGB",(side,side),"#fffdf7")
    surface=ImageDraw.Draw(page)
    x=y=side/2
    ink="#242c2a"
    width=max(1,round(board.stroke_mm*unit))
    for index in range(board.bit_count+1):
        radius=round(unit*(board.inner_radius+index*board.width_mm))
        ring_edges(surface,(x,y),radius,"#9f9886",1)
    font=ImageFont.load_default(size=max(9,round(unit*2.55)))
    for element in board.geometry()["rows"]:
        k=element["station"]
        theta=board.angle(k)
        for a,((u,v),digit) in enumerate(zip(element["centres_mm"],element["counter_bits"],strict=True)):
            u,v=u*unit,v*unit
            side=board.width_mm*unit*.30
            surface.ellipse((u-side,v-side,u+side,v+side),fill=None if digit else ink,outline=ink,width=width)
        radius=board.outer_radius+3
        a,b=board.locate(radius,theta)
        if k==0 or board.stations<35 or k%2==0:
            surface.text((a*unit,b*unit),str(k),fill=ink,font=font,anchor="mm")
    surface.text((9*unit,(board.page-8)*unit),f"{board.encoding.upper()} · print at actual size",fill=ink,font=font)
    return page


def sheet(board,format_,values):
    dpi=integer(values.get("dpi",180),"Print resolution",96,270)
    photo=proof_image(board,dpi)
    if format_=="png":
        return png_buffer(np.asarray(photo))
    if format_!="pdf":
        raise InputError("Choose a collar PNG or PDF.")
    result=BytesIO()
    photo.save(result,format="PDF",resolution=dpi)
    return result.getvalue()




def compare_measured(board,data):
    actual=mapping(data,"Printed collar measurements")
    scale_x=value_range(actual.get("diameter_x_mm"),"Measured horizontal diameter",2,400)
    scale_y=value_range(actual.get("diameter_y_mm"),"Measured vertical diameter",2,400)
    limit=value_range(actual.get("maximum_error_mm",.45),"Maximum diameter difference",.05,8)
    reference=board.outer_radius*2
    out=[round(scale_x-reference,5),round(scale_y-reference,5)]
    return {"status":"within" if max(abs(x) for x in out)<=limit else "rescale",
            "target_diameter_mm":reference,"actual_diameters_mm":[scale_x,scale_y],
            "errors_mm":out,"suggested_independent_scale":[round(reference/scale_x,6),round(reference/scale_y,6)],
            "print_settings":asdict(board)}
