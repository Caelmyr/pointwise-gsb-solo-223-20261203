"""Render the actual retained wheel order with counter positions and leaf identities."""

from math import cos,pi,sin
from xml.etree import ElementTree as ET

from .values import InputError, value_range


SVG="http://www.w3.org/2000/svg"
ET.register_namespace("",SVG)


def item(parent,name,**args):
    return ET.SubElement(parent,f"{{{SVG}}}{name}",{key.replace("_","-"):str(value) for key,value in args.items()})


def point(radius,angle):
    return round(390+radius*cos(angle),3),round(400+radius*sin(angle),3)


def line(svg,from_,to_,tone="#bd7550",dash=None,width=1.5):
    path={"x1":from_[0],"y1":from_[1],"x2":to_[0],"y2":to_[1],"stroke":tone,"stroke_width":width}
    if dash:
        path["stroke_dasharray"]=dash
    return item(svg,"line",**path)


def centre_text(svg,at,text,font=14,tone="#e6e2d3"):
    label=item(svg,"text",x=at[0],y=at[1],text_anchor="middle",fill=tone,font_size=font,
               font_family="ui-monospace,monospace")
    label.text=str(text)
    return label


def path_motion(svg,n):
    start=-pi/2+.06
    finish=start+pi/7
    radius=108.
    first=point(radius,start)
    last=point(radius,finish)
    item(svg,"path",d=f"M {first[0]} {first[1]} A {radius} {radius} 0 0 1 {last[0]} {last[1]}",
         stroke="#dd956a",stroke_width="2",fill="none")
    tip=point(radius,finish-.09)
    line(svg,last,(tip[0]+1,tip[1]+11),width=2)
    centre_text(svg,(390,406),f"{n} observed stops",16)


def wheel_svg(installed):
    root=ET.Element(f"{{{SVG}}}svg",{"viewBox":"0 0 780 840","role":"img","width":"780","height":"840"})
    item(root,"title").text=installed.document.title
    item(root,"desc").text="Assembled outer wheel: upper and lower halves at each recorded stop, one indicated physical zero."
    item(root,"rect",x=0,y=0,width=780,height=840,fill="#26383b")
    for radius in (135,230,274):
        item(root,"circle",cx=390,cy=400,r=radius,stroke="#486365",stroke_width="1.5",fill="none")
    centre_text(root,(390,33),installed.document.title[:65],22)
    count=installed.stations
    for row in installed.synthesis()["stops"]:
        station=row["station"]
        bearing=2*pi*station/count - pi/2
        x,y=point(230,bearing)
        chosen="#e4b074" if station==0 else "#a8c4b8"
        pin=item(root,"circle",cx=x,cy=y,r=7 if station==0 else 4,fill=chosen)
        name=row["joint_symbol"] or "?"
        item(pin,"title").text=f"Position {station}: upper {row['upper']['serial']} and lower {row['lower']['serial']}"
        a,b=point(274,bearing)
        far=point(304,bearing)
        line(root,(x,y),(a,b),tone="#728f89")
        centre_text(root,(far[0],far[1]+4),f"{station}:{name}",9 if count>26 else 13,chosen)
    path_motion(root,count)
    centre_text(root,(390,815),"Copper marks the retained zero • arrows show forward wheel motion",13)
    if installed.module.synthetic:
        centre_text(root,(390,842),"Generated instructional record",12)
    return ET.tostring(root,encoding="utf-8",xml_declaration=True)


def lookup_edges(installed,labels):
    readbacks={
        "visible_order":installed.synthesis()["stops"],
        "target":labels,
    }
    rows=[]
    for needle,item_ in enumerate(readbacks["visible_order"]):
        expected=labels[needle]
        seen=item_["joint_symbol"]
        rows.append({"station":needle,"actual_known_symbol":seen,"desired_symbol":expected,
                     "status":"matches" if seen==expected else "different" if seen else "needs-proof",
                     "upper_label":item_["upper"]["label"],"lower_label":item_["lower"]["label"]})
    return rows


def labeled(bench,installed,settings):
    raw=settings.get("labels")
    if not isinstance(raw,list) or len(raw)!=installed.stations or any(not isinstance(item,str) for item in raw):
        raise InputError("Enter one known display symbol for each actual stop.")
    readings=lookup_edges(installed,raw)
    status="different" if any(row["status"]=="different" for row in readings) else (
        "needs-proof" if any(row["status"]=="needs-proof" for row in readings) else "matches")
    return {"status":status,"rows":readings,"orientation":"forward, from the assembled physical zero"}
