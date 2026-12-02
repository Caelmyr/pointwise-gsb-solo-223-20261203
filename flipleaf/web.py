"""Browser API for isolated originals, mechanical order, printing, and evidence receipt."""

from io import BytesIO
import json
from os import environ
from pathlib import Path

from flask import Flask,abort,jsonify,request,send_file
from PIL import Image

from . import archive,batching,collar,contact,demo,diagnostics,fabrication,handover_service,mechanics,sourceqa,wheelmap
from .domain import Assembly,Capture,Leaf,Module
from .frame import MAX_UPLOAD
from .store import Absent,Store,pack
from .values import InputError,integer,mapping,record_id


STATIC=Path(__file__).resolve().parents[1]/"web"
WRITES=frozenset(("POST","PUT","PATCH","DELETE"))


def payload():
    return mapping(request.get_json(),"Request body")


def document():
    try:
        return mapping(json.loads(request.form.get("document","{}")),"Capture information")
    except json.JSONDecodeError as reason:
        raise InputError("The uploaded camera information cannot be read.") from reason


def upload(name,optional=False,max=MAX_UPLOAD):
    selection=request.files.get(name)
    if selection is None:
        if optional:
            return None,None
        raise InputError(f"Select a {name} file first.")
    data=selection.stream.read(max+1)
    if not data or len(data)>max:
        raise InputError(f"The {name} image is empty or too large.")
    return data,selection.filename or "source.bin"


def item(raw,media,name=None,download=False,sha=None):
    return send_file(BytesIO(raw),mimetype=media,download_name=name,max_age=0,
                     etag=sha or False,as_attachment=download)


def mime(data):
    try:
        with Image.open(BytesIO(data)) as content:
            return Image.MIME.get(content.format,"application/octet-stream")
    except (OSError,ValueError):
        return "application/octet-stream"


def finding_plain(saved):
    return {name:value for name,value in saved.items() if name!="preview"} | {"image":saved["preview"] is not None}


def create_app(root=None):
    web=Flask(__name__,static_folder=str(STATIC),static_url_path="/assets")
    web.config.update(MAX_CONTENT_LENGTH=104*1024**2,MAX_FORM_MEMORY_SIZE=270_000,MAX_FORM_PARTS=24)
    store=Store(root or environ.get("FLIPLEAF_DATA",".local"))

    @web.before_request
    def local():
        origin=request.headers.get("Origin","")
        if request.method in WRITES and origin and origin!=request.host_url.rstrip("/"):
            abort(403)

    @web.after_request
    def security(result):
        result.headers.setdefault("X-Content-Type-Options","nosniff")
        result.headers.setdefault("X-Frame-Options","DENY")
        result.headers.setdefault("Referrer-Policy","same-origin")
        result.headers.setdefault("Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if request.path.startswith("/api/"):
            result.headers["Cache-Control"]="no-store"
        return result

    @web.errorhandler(InputError)
    def invalid(exc):
        return jsonify(error=str(exc)),422

    @web.errorhandler(Absent)
    def missing(exc):
        return jsonify(error=str(exc)),404

    @web.errorhandler(400)
    def unreadable(exc):
        return jsonify(error="The JSON or multipart body cannot be read."),400

    @web.errorhandler(413)
    def size(exc):
        return jsonify(error="The upload exceeds the maximum supported size."),413

    @web.get("/")
    def index():
        return web.send_static_file("index.html")

    @web.get("/api/health")
    def ready():
        store.health()
        return jsonify(service="FlipLeaf",status="ready")

    @web.get("/api/operations")
    def operations():
        return jsonify(operations={key:model[0] for key,model in diagnostics.OPERATIONS.items()},
                       camera_checks=[*sourceqa.CHECKS,*sourceqa.PAIRED,"native colour sample"])

    @web.post("/api/demo")
    def open_demo():
        return jsonify(demo.create(store)),201

    @web.get("/api/modules")
    def all_modules():
        return jsonify(modules=store.modules())

    @web.post("/api/modules")
    def make_module():
        made=Module.read(payload())
        return jsonify(id=store.add_module(made),module=made.payload()),201

    @web.get("/api/modules/<module>")
    def single(module):
        main=store.module(module)
        return jsonify(id=module,module=main.payload(),leaves=store.leaves(module),photos=store.photos(module),
                       assemblies=store.assemblies(module),findings=store.findings(module))

    @web.post("/api/modules/<module>/leaves")
    def add_leaf(module):
        store.module(module)
        leaf=Leaf.read(payload())
        new=store.add_leaf(module,leaf)
        return jsonify(leaf=store.leaf(module,new)),201

    @web.post("/api/modules/<module>/photos")
    def add_photo(module):
        main=store.module(module)
        information=document()
        capture=Capture.read(information,main)
        photo,name=upload("image")
        separate,_=upload("support",optional=True)
        key=store.add_photo(module,capture,photo,separate,name,information.get("leaf_id") or None)
        return jsonify(photo=store.photo(module,key)),201

    @web.post("/api/modules/<module>/photo-import")
    def import_originals(module):
        data,_=upload("archive",max=batching.ARCHIVE_LIMIT)
        action=request.form.get("action")
        if action not in ("preview","keep"):
            raise InputError("Choose preview or keep for the complete image set.")
        result=batching.prepare(store,module,data,adopt=action=="keep")
        return jsonify(result),201 if action=="keep" else 200

    @web.get("/api/modules/<module>/photos/<photo>")
    def photo_record(module,photo):
        return jsonify(photo=store.photo(module,photo),registrations=store.registrations(photo))

    @web.get("/api/modules/<module>/photos/<photo>/<form>")
    def fetch_source(module,photo,form):
        model=store.photo(module,photo,raw=True)
        download=request.args.get("download")=="yes"
        if form=="source":
            raw=model["original"]
            return item(raw,mime(raw),model["original_name"],download,model["source_sha256"])
        if form=="mask":
            if not model["support"]:
                raise Absent("No separate support file was received for this original.")
            return item(model["support"],mime(model["support"]),"capture-support.png",download,model["support_sha256"])
        if form not in ("registered","support"):
            raise Absent("Choose source, mask, registered or support for the original.")
        version=request.args.get("version")
        binding={photo:version} if version else None
        sourced=mechanics.Bench(store,module,binding).opened(photo)
        result=sourced.view.photo_png() if form=="registered" else sourced.view.support_png()
        return item(result,"image/png",f"{form}.png",download)

    @web.post("/api/modules/<module>/photos/<photo>/register")
    def save_registration(module,photo):
        physical=store.module(module)
        _,capture,frame=store.material(module,photo,physical)
        chosen=mechanics.align(frame,capture,physical,payload())
        return jsonify(registration={"id":store.keep_registration(photo,chosen),**chosen}),201

    @web.post("/api/modules/<module>/photos/<photo>/probe")
    def native_read(module,photo):
        bench=mechanics.Bench(store,module)
        return jsonify(mechanics.native_position(bench,photo,payload().get("position")))

    @web.post("/api/modules/<module>/assemblies")
    def save_order(module):
        return jsonify(mechanics.register_retained(store,module,payload())),201

    @web.post("/api/modules/<module>/preview-order")
    def preview(module):
        bench=mechanics.Bench(store,module)
        order=Assembly.read(payload(),bench.module)
        fit=bench.order(order)
        return jsonify(synthesis=fit.synthesis(),versions=bench.versions())

    @web.get("/api/modules/<module>/assemblies/<assembly>")
    def chosen_order(module,assembly):
        bench=mechanics.Bench(store,module)
        stored,physical=bench.saved(assembly)
        return jsonify(id=stored["id"],created=stored["created"],versions=stored["versions"],
                       assembly=stored["data"].payload(),synthesis=physical.synthesis(),
                       receipts=store.receipts(assembly))

    @web.get("/api/modules/<module>/assemblies/<assembly>/stop/<int:stop>")
    def draw_stop(module,assembly,stop):
        bench=mechanics.Bench(store,module)
        _,found=bench.saved(assembly)
        selected=integer(stop,"Physical stop",0,found.stations-1)
        return item(found.image(selected).png(),"image/png",f"stop-{selected:02d}.png",
                    request.args.get("download")=="yes")

    @web.post("/api/modules/<module>/assemblies/<assembly>/receipt")
    def new_receipt(module,assembly):
        result=mechanics.receive_cycle(store,module,assembly,payload())
        return jsonify(receipt=result),201

    @web.get("/api/modules/<module>/assemblies/<assembly>/receipts/<receipt>/archive")
    def download_receipt(module,assembly,receipt):
        bench=mechanics.Bench(store,module)
        bench.saved(assembly)
        record_id(receipt,"receipt")
        chosen=next((item for item in store.receipts(assembly) if item["id"]==receipt),None)
        if not chosen:
            raise Absent("The receipt does not belong to the selected assembly.")
        result=archive.serialize(receipt,"receipt",archive.receipt_members(store,bench,chosen))
        return item(result,"application/zip","flipleaf-receipt.zip",True)

    @web.get("/api/modules/<module>/assemblies/<assembly>/receipts/<receipt>/contact/<mode>")
    def retained_contact(module,assembly,receipt,mode):
        bench=mechanics.Bench(store,module)
        _,wheel=bench.saved(assembly)
        record_id(receipt,"receipt")
        saved=next((row for row in store.receipts(assembly) if row["id"]==receipt),None)
        if saved is None:
            raise Absent("This receipt does not belong to the retained physical wheel.")
        sources=[{"station":row["expected_counter"],"photo":row["actual"]["capture"]} for row in saved["rows"]]
        for row in saved["rows"]:
            bench.bindings[row["actual"]["capture"]]=row["actual"]["registration"]
        if not sources:
            raise InputError("This receipt did not retain any complete photographing setup.")
        first=saved["rows"][0]
        before={"frames":sources,"title":saved["title"],"compare":first["configuration"],"page":request.args.get("page",0)}
        output=contact.render(bench,wheel,before,"pdf" if mode=="pdf" else "image")
        mime="application/pdf" if mode=="pdf" else "image/png"
        return item(output,mime,"checked-stop-contact."+("pdf" if mode=="pdf" else "png"),mode=="pdf")

    @web.get("/api/modules/<module>/assemblies/<assembly>/export/<kind>")
    def export_order(module,assembly,kind):
        bench=mechanics.Bench(store,module)
        record,installed=bench.saved(assembly)
        data=dict(request.args)
        selected=data.pop("slots",None)
        if selected:
            data["pieces"]=[integer(raw,"Printed leaf slot",0,installed.stations-1) for raw in selected.split(",")]
        pieces=fabrication.direct(installed,data.get("pieces"))
        if kind=="pdf":
            return item(fabrication.pdf(bench.module,pieces,data),"application/pdf","replacement-leaves-duplex.pdf",True)
        if kind=="csv":
            return item(archive.csv_bytes(installed.synthesis()["stops"]),"text/csv","installed-stops.csv",True)
        if kind=="zip":
            raw=archive.serialize(assembly,"assembly",archive.assembly_members(store,bench,record,installed,data))
            if request.args.get("verify_contents")=="yes":
                return jsonify(members=archive.stable_entries(raw))
            return item(raw,"application/zip","flipleaf-assembly.zip",True)
        if kind=="wheel":
            return item(wheelmap.wheel_svg(installed),"image/svg+xml","retained-wheel.svg",True)
        if kind=="placements":
            return jsonify(fabrication.placements(bench.module,pieces,data))
        raise Absent("Choose PDF, CSV, ZIP or placement geometry.")

    @web.get("/api/modules/<module>/counter-collar/<kind>")
    def print_collar(module,kind):
        machine=store.module(module)
        data=dict(request.args)
        document=collar.Collar.read(data,machine.stations)
        if kind=="json":
            return jsonify(document.geometry())
        media="application/pdf" if kind=="pdf" else "image/png"
        return item(collar.sheet(document,kind,data),media,f"counter-collar.{kind}",True)

    @web.post("/api/modules/<module>/assemblies/<assembly>/print-contacts")
    def print_contacts(module,assembly):
        bench=mechanics.Bench(store,module)
        _,installed=bench.saved(assembly)
        result=contact.render(bench,installed,payload(),"pdf")
        return item(result,"application/pdf","installed-stop-contact-proof.pdf",True)

    @web.post("/api/modules/<module>/artwork-print")
    def print_artwork(module):
        bench=mechanics.Bench(store,module)
        data=payload()
        pieces=fabrication.from_art(bench,data)
        result=fabrication.pdf(bench.module,pieces,data.get("printing") or {})
        return item(result,"application/pdf","replacement-artwork-duplex.pdf",True)

    @web.post("/api/modules/<module>/measure")
    def run_measure(module):
        _,report=diagnostics.evaluate(store,module,payload())
        if request.args.get("image")=="yes":
            if not report.picture:
                raise Absent("This operation returns numeric evidence only.")
            return item(report.picture,"image/png","diagnostic.png")
        return jsonify(result=report.output,image=report.picture is not None)

    @web.post("/api/modules/<module>/findings")
    def retain_findings(module):
        values=payload()
        settings,report=diagnostics.evaluate(store,module,values)
        identity=store.keep_finding(module,values.get("title",""),settings["operation"],settings,report.output,report.picture)
        return jsonify(finding=finding_plain(store.finding(module,identity))),201

    @web.get("/api/modules/<module>/findings/<finding>")
    def view_finding(module,finding):
        return jsonify(finding=finding_plain(store.finding(module,finding)))

    @web.get("/api/modules/<module>/findings/<finding>/image")
    def finding_image(module,finding):
        found=store.finding(module,finding)
        if not found["preview"]:
            raise Absent("This retained finding has no image.")
        return item(found["preview"],"image/png","diagnostic.png")

    @web.post("/api/modules/<module>/findings/<finding>/replay")
    def recompute(module,finding):
        saved=store.finding(module,finding)
        inputs=saved["inputs"]
        _,fresh=diagnostics.evaluate(store,module,inputs,inputs["registrations"])
        return jsonify(status="same" if pack(fresh.output)==pack(saved["result"]) else "changed",
                       exact_preview=fresh.picture==saved["preview"],result=fresh.output)

    @web.post("/api/demo-handover")
    def open_handover_demo():
        return jsonify(demo.create_handover(store)),201

    @web.post("/api/modules/<module>/handover/plan")
    def plan_handover(module):
        card,candidates=handover_service.plan(store,module,payload())
        return jsonify(work_card=card.payload(),candidates=candidates)

    @web.post("/api/modules/<module>/handovers")
    def keep_handover(module):
        result=handover_service.create_handover(store,module,payload())
        return jsonify(handover=result),201

    @web.get("/api/modules/<module>/handovers")
    def list_handovers(module):
        return jsonify(handovers=store.handovers(module))

    @web.get("/api/modules/<module>/handovers/<handover>")
    def view_handover(module,handover):
        record,_=handover_service.get_handover(store,module,handover)
        return jsonify(id=record["id"],created=record["created"],work_card=record["work_card"],
                       candidates=record["candidates"],adopted=record["adopted"],
                       runs=store.handover_runs(handover))

    @web.post("/api/modules/<module>/handovers/<handover>/frame")
    def synthetic_frame(module,handover):
        result=handover_service.render_synthetic_frame(store,module,handover,payload())
        png=result.pop("png",None)
        if png is None:
            return jsonify(result),201
        return item(png,"image/png","handover-frame.png",request.args.get("download")=="yes")

    @web.post("/api/modules/<module>/handovers/<handover>/accept")
    def accept_handover(module,handover):
        result=handover_service.accept(store,module,handover,payload())
        return jsonify(run=result),201

    @web.get("/api/modules/<module>/handovers/<handover>/archive")
    def handover_archive(module,handover):
        run=request.args.get("run")
        raw=handover_service.archive_bytes(store,module,handover,run)
        return item(raw,"application/zip","flipleaf-handover.zip",True)

    @web.post("/api/archive/check")
    def check_archive():
        raw,_=upload("archive",max=archive.MAX_BUNDLE)
        return jsonify(archive.validate_bundle(raw,request.form.get("expected") or None))

    return web
