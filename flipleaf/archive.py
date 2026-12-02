"""Ship an immutable assembly, an actual printing, and its byte-verifiable sources."""

from csv import DictWriter
from io import BytesIO,StringIO
import json
from pathlib import PurePosixPath
from zipfile import BadZipFile,ZipFile,ZIP_DEFLATED

from .fabrication import direct,pdf,placements
from .store import digest,pack
from .values import InputError


SCHEMA="flipleaf-assembly/1"
MAX_BUNDLE=100*1024**2
MAX_MEMBERS=220
MIMES={".png":"image/png",".jpeg":"image/jpeg",".jpg":"image/jpeg",".webp":"image/webp",".tif":"image/tiff",".tiff":"image/tiff"}


def binary_extension(filename):
    extension=PurePosixPath(filename).suffix.lower()
    return extension if extension in MIMES else ".bin"


def cell(value):
    if isinstance(value,(dict,list,tuple)):
        return pack(value)
    if isinstance(value,str) and value.startswith(("=","+","-","@","\t","\r")):
        return "'"+value
    return value


def csv_bytes(rows):
    records=[row for row in rows if isinstance(row,dict)]
    fields=list(dict.fromkeys(name for row in records for name in row))
    if not fields:
        return b""
    text=StringIO(newline="")
    writer=DictWriter(text,fieldnames=fields)
    writer.writeheader()
    writer.writerows({key:cell(value) for key,value in row.items()} for row in records)
    return text.getvalue().encode("utf-8-sig")


def flat_witness(report):
    rows=[]
    for item in report.get("rows",[]):
        upper=item["parts"]["upper"]
        lower=item["parts"]["lower"]
        rows.append({"station":item["expected_counter"],"status":item["status"],"upper":upper["status"],
                     "upper_support":upper["coverage"],"lower":lower["status"],"lower_support":lower["coverage"],
                     "photo":item["actual"]["capture"],"counter":item["actual_counter"]})
    return rows


def originals(store,module,items):
    entries={}
    for key in sorted(items):
        info=store.photo(module,key,raw=True)
        image=info.pop("original")
        mask=info.pop("support")
        prefix=f"originals/{key}"
        extension=binary_extension(info["original_name"])
        entries[f"{prefix}/capture{extension}"]=image
        if mask is not None:
            entries[f"{prefix}/independent-support.bin"]=mask
        register=items[key]
        if register:
            info["registration"]=store.registration(key,register)
        entries[f"{prefix}/record.json"]=pack(info).encode()
    return entries


def assembly_members(store,bench,record,physical,settings):
    used=direct(physical,settings.get("pieces"))
    preview=physical.synthesis()
    print_layout=placements(bench.module,used,settings)
    document={"id":record["id"],"created":record["created"],
              "module":bench.module.payload(),"assembly":physical.document.payload(),
              "bound_registrations":record["versions"],"synthesis":preview,
              "print_placement":print_layout}
    selected=bench.versions()
    files={"assembly.json":pack(document).encode(),
           "installed-stops.csv":csv_bytes(preview["stops"]),
           "print-placement.csv":csv_bytes(print_layout["rows"]),
           "leaf-faces-duplex.pdf":pdf(bench.module,used,settings),
           "assembly-readme.txt":archive_instructions(),
           "native-source-versions.csv":csv_bytes(flatten_sources(record["versions"])),
           **originals(store,bench.module_id,selected)}
    if settings.get("include_stop_images",False):
        for i in range(physical.stations):
            files[f"projection/station-{i:02d}.png"]=physical.image(i).png()
    return files


def receipt_members(store,bench,selected):
    proofs={row["actual"]["capture"]:row["actual"]["registration"] for row in selected["rows"]}
    return {"receipt.json":pack(selected).encode(),"verification.csv":csv_bytes(flat_witness(selected)),
            **originals(store,bench.module_id,proofs)}


def serialize(ident,source,members):
    if len(members)>MAX_MEMBERS or sum(map(len,members.values()))>MAX_BUNDLE:
        raise InputError("The archive exceeds its member or byte budget. Use a smaller job.")
    listing={name:{"sha256":digest(raw),"bytes":len(raw)} for name,raw in sorted(members.items())}
    wrapper={"format":SCHEMA,"record":ident,"kind":source,"members":listing}
    output=BytesIO()
    with ZipFile(output,"w",compression=ZIP_DEFLATED,compresslevel=3) as archive:
        for name,content in members.items():
            archive.writestr(name,content)
        archive.writestr("manifest.json",pack(wrapper))
    return output.getvalue()


def valid_entry(name):
    if not name or "\\" in name or PurePosixPath(name).is_absolute():
        return False
    return all(element not in ("",".","..") for element in name.split("/"))


def entries(archive):
    selected=archive.infolist()
    filenames=[entry.filename for entry in selected]
    if len(filenames)>MAX_MEMBERS+1 or len(filenames)!=len(set(filenames)):
        raise InputError("Duplicate or excessive bundle paths.")
    if not all(valid_entry(name) for name in filenames):
        raise InputError("An archive member has an unsafe path.")
    if sum(entry.file_size for entry in selected)>MAX_BUNDLE:
        raise InputError("Expanded bundle exceeds its safe read limit.")
    if "manifest.json" not in filenames or archive.getinfo("manifest.json").file_size>200_000:
        raise InputError("No readable FlipLeaf manifest.")
    raw=json.loads(archive.read("manifest.json"))
    if not isinstance(raw,dict) or raw.get("format")!=SCHEMA or not isinstance(raw.get("members"),dict):
        raise InputError("This doesn't have a FlipLeaf bundle manifest.")
    return raw,filenames


def validate_bundle(raw,expected=None):
    try:
        with ZipFile(BytesIO(raw)) as source:
            markup,filenames=entries(source)
            descriptors=markup["members"]
            rows=[]
            for name,entry in sorted(descriptors.items()):
                if not isinstance(entry,dict):
                    raise InputError("A recorded name is missing an expected length or SHA.")
                if name not in filenames or name=="manifest.json":
                    rows.append({"name":name,"state":"missing"})
                    continue
                payload=source.read(name)
                sha=digest(payload)
                good=sha==entry.get("sha256") and len(payload)==entry.get("bytes")
                rows.append({"name":name,"state":"matches" if good else "changed","sha256":sha,"bytes":len(payload)})
            extra=sorted(set(filenames)-set(descriptors)-{"manifest.json"})
            same=all(row["state"]=="matches" for row in rows) and not extra
            status="unrelated" if expected and markup.get("record")!=expected else "matches" if same else "different"
            return {"status":status,"record":markup.get("record"),"kind":markup.get("kind"),"rows":rows,"unexpected":extra}
    except (BadZipFile,RuntimeError,OSError,TypeError,ValueError) as exc:
        if isinstance(exc,InputError):
            raise
        raise InputError("Choose a structurally valid evidence archive.") from exc


def archive_instructions():
    return (
        "FLIPLEAF ASSEMBLY EXCHANGE\n"
        "The native source bytes and their selected calibration are preserved per photograph.\n"
        "A physical leaf's upper face belongs to its current stop; the same leaf's other face belongs to the next stop.\n"
        "Read the installed-stops table from the saved zero. Use the physical scale and the chosen duplex print setting.\n"
        "Compare the returned actual rotor in a separate receipt, with its own original photographs.\n"
        "Magenta in a print rendering indicates original pixels for which the workbench had no evidence.\n"
    ).encode()


def flatten_sources(details):
    return [{"capture":key,"registration":value} for key,value in sorted(details.items())]


def stable_entries(data):
    """The transport archive metadata may vary; only member bytes are physical evidence."""
    with ZipFile(BytesIO(data)) as packet:
        manifest=entries(packet)[0]
        return {key:digest(packet.read(key)) for key in manifest["members"]}
