"""Inspect and import intact image sets without losing physical face associations."""

from io import BytesIO
import json
from pathlib import PurePosixPath
from zipfile import BadZipFile,ZipFile

from .archive import valid_entry
from .domain import Capture,basename
from .mechanics import align
from .store import Store,digest
from .values import InputError,boolean,mapping,sequence


ARCHIVE_FORMAT="flipleaf-originals/1"
ARCHIVE_LIMIT=72*1024**2
IMAGE_LIMIT=18*1024**2


def packet_entries(packet):
    entries=packet.infolist()
    names=[row.filename for row in entries]
    if len(names)>85 or len(names)!=len(set(names)) or not all(valid_entry(name) for name in names):
        raise InputError("Use unique safe file paths for the original photographs.")
    if sum(row.file_size for row in entries)>ARCHIVE_LIMIT:
        raise InputError("This batch cannot be opened within the decompressed limit.")
    return {row.filename:row for row in entries}


def contents(packet,entries,name,limit=IMAGE_LIMIT,optional=False):
    if not name and optional:
        return None
    if not isinstance(name,str) or name not in entries:
        raise InputError("The image manifest references a missing archive member.")
    if entries[name].file_size<1 or entries[name].file_size>limit:
        raise InputError("A declared image is empty or exceeds its limit.")
    with packet.open(name) as stream:
        data=stream.read(limit+1)
    if len(data)!=entries[name].file_size:
        raise InputError("A native image did not expand to its declared size.")
    return data


def verify_identity(wanted,available):
    if wanted.kind != "leaf":
        return None
    current=available.get(wanted.serial)
    if current is None:
        raise InputError(f"Register physical leaf {wanted.serial} before importing its original.")
    return current


def files_used(doc):
    first=doc.get("image")
    second=doc.get("support")
    result=[first]+([second] if second else [])
    if not all(isinstance(chosen,str) for chosen in result):
        raise InputError("Source paths must be recorded as text.")
    return result


def read_set(packet,entries,manifest,module,leaves):
    declared=sequence(manifest.get("photos"),"Original set",1,40)
    packed=[]
    booked={"originals.json"}
    skin={row["serial"]:row["id"] for row in leaves}
    for item in declared:
        control=mapping(item,"Original photo")
        matched=files_used(control)
        if len(matched)!=len(set(matched)) or any(name in booked for name in matched):
            raise InputError("Each photo and its mask must name a separate original inside the batch.")
        booked.update(matched)
        specs=Capture.read(control.get("metadata"),module)
        original=contents(packet,entries,control.get("image"))
        support=contents(packet,entries,control.get("support"),optional=True)
        initial=Store.make_frame(original,support,specs)
        orientation=control.get("registration")
        registered=align(initial,specs,module,orientation) if orientation is not None else None
        required=verify_identity(specs,skin)
        label=basename(control.get("name",PurePosixPath(control["image"]).name))
        packed.append({"capture":specs,"file":label,"leaf":required,"original":original,"support":support,
                       "source_sha256":digest(original),"support_sha256":digest(support),"registration":registered,
                       "width_px":initial.shape[1],"height_px":initial.shape[0],
                       "supported_fraction":round(float(initial.valid.mean()),4)})
    if set(entries)!=booked:
        raise InputError("There are undeclared images in this batch.")
    return packed


def parse(raw,module,leaves):
    try:
        with ZipFile(BytesIO(raw)) as packet:
            claimed=packet_entries(packet)
            details=contents(packet,claimed,"originals.json",190_000)
            manifest=mapping(json.loads(details),"Originals manifest")
            if manifest.get("format")!=ARCHIVE_FORMAT:
                raise InputError("Choose a flipleaf-originals/1 manifest.")
            if boolean(manifest.get("synthetic",False),"Generated-data flag") and not module.synthetic:
                raise InputError("A known generated set belongs on a practice module.")
            return read_set(packet,claimed,manifest,module,leaves)
    except (OSError,BadZipFile,RuntimeError,ValueError) as exc:
        if isinstance(exc,InputError):
            raise
        raise InputError("This archive could not be read as an original image set.") from exc


def prepare(store,module_id,raw,adopt=False):
    module=store.module(module_id)
    accepted=parse(raw,module,store.leaves(module_id))
    public=[]
    for source in accepted:
        row={key:value for key,value in source.items() if key not in ("original","support","capture")}
        row["capture"]=source["capture"].payload()
        public.append(row)
    response={"count":len(accepted),"registered":sum(item["registration"] is not None for item in accepted),"rows":public}
    if not adopt:
        return response | {"status":"checked"}
    written=store.import_photos(module_id,accepted)
    return response | {"status":"imported","photos":written}
