"""Place real observed registered stops next to their reconstructed expected faces."""

from io import BytesIO
from math import ceil

import numpy as np
from PIL import Image,ImageDraw,ImageFont

from .camera import png_buffer
from .mechanics import witness_at
from .values import InputError,integer,mapping,record_id,sequence,text_value


INK="#25383a"
PAPER="#f8ecda"
TONE={"matches":"#446e66","different":"#a34735","needs-proof":"#b57935"}


def row_cells(bench,installed,options):
    raw=sequence(options.get("frames"),"Photographed stops for contact proof",1,min(24,installed.stations))
    rows=[]
    used=set()
    for value in raw:
        item=mapping(value,"Contact source")
        counter=integer(item.get("station"),"Physical stop",0,installed.stations-1)
        if counter in used:
            raise InputError("A contact page uses at most one photographed witness per stop.")
        used.add(counter)
        selected=record_id(item.get("photo"),"Independent photographed stop")
        observed=bench.opened(selected)
        actual,result=witness_at(bench,installed,selected,counter,options.get("compare") or {})
        rows.append((counter,actual,installed.image(counter),observed,result))
    return sorted(rows,key=lambda row:row[0])


def plate_rgba(pixels,support):
    return Image.fromarray(np.dstack([pixels,(support*255).astype(np.uint8)]))


def show_into(sheet,source,at,limit):
    image=source.copy()
    image.thumbnail(limit,Image.Resampling.LANCZOS)
    if image.mode=="RGBA":
        sheet.paste(image,at,image)
    else:
        sheet.paste(image,at)


def status_card(draw,text,at,size=14,fill=INK):
    font=ImageFont.load_default(size=size)
    draw.text(at,str(text),font=font,fill=fill)


def one_board(subject,start,chunk,sample_count):
    width,height=1070,104+214*len(chunk)+32
    sheet=Image.new("RGB",(width,height),PAPER)
    line=ImageDraw.Draw(sheet)
    line.rectangle((0,0,width,94),fill=INK)
    status_card(line,subject[:90],(29,19),24,"#f7e3c3")
    title=f"Independent service contacts · {sample_count} overall stops · supplied evidence page {start+1}"
    status_card(line,title,(29,57),13,"#c5d2ca")
    for index,(counter,result,expected,actual,heat) in enumerate(chunk):
        y=102+214*index
        status_card(line,f"Position {counter}: {result['status']}",(28,y+3),16,TONE.get(result["status"],INK))
        one,two=plate_rgba(expected.rgb,expected.valid),plate_rgba(actual.view.rgb,actual.view.valid)
        heat=Image.open(BytesIO(heat))
        for col,label,picture in ((28,"Expected",one),(376,"Actual",two),(728,"Paired support and differences",heat)):
            line.rectangle((col,y+30,col+310,y+174),fill="#2b3f42")
            show_into(sheet,picture,(col+4,y+33),(301,131))
            status_card(line,label,(col,y+181),12)
        for j,name in enumerate(("upper","lower")):
            detail=result["parts"][name]
            status_card(line,f"{name} {detail['coverage']:.0%}",(610+69*j,y+4),12)
        line.line((28,y+205,width-29,y+205),fill="#d1bb9e",width=1)
    return sheet


def render(bench,installed,options,kind):
    data=mapping(options,"Contact proof")
    rows=row_cells(bench,installed,data)
    subject=text_value(data.get("title","Observed installed stops"),"Proof title",100)
    if bench.module.synthetic:
        subject="TRAINING · "+subject
    page_count=ceil(len(rows)/4)
    if kind=="image":
        index=integer(data.get("page",0),"Proof page",0,page_count-1)
        return png_buffer(np.asarray(one_board(subject,index,rows[index*4:(index+1)*4],len(rows))))
    if kind!="pdf":
        raise InputError("Choose contact PDF or one contact PNG.")
    pages=[one_board(subject,index,rows[index*4:(index+1)*4],len(rows)) for index in range(page_count)]
    buffer=BytesIO()
    pages[0].save(buffer,format="PDF",resolution=150,save_all=True,append_images=pages[1:])
    return buffer.getvalue()


def contact_report(bench,installed,controls):
    rows=row_cells(bench,installed,controls)
    states={item[1]["status"] for item in rows}
    data={"rows":[row[1] for row in rows],"available_print_pages":ceil(len(rows)/4),
          "selected_count":len(rows),"total_physical_stops":installed.stations,
          "status":"different" if "different" in states else "needs-proof" if "needs-proof" in states else "matches"}
    return data,render(bench,installed,controls,"image")
