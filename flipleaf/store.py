"""Transactional catalog of physical leaves, photos, and retained installed orders."""

from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .domain import MAX_ART, MAX_LEAVES, MAX_MODULES, MAX_SCANS, Assembly, Capture, Leaf, Module, basename
from .frame import from_upload
from .values import InputError, now_iso, record_id, text_value


SCHEMA = """
CREATE TABLE IF NOT EXISTS module (
  id TEXT PRIMARY KEY, body TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS leaf (
  id TEXT PRIMARY KEY, module TEXT NOT NULL REFERENCES module(id), serial TEXT NOT NULL,
  data TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(module, serial)
);
CREATE TABLE IF NOT EXISTS photo (
  id TEXT PRIMARY KEY, module TEXT NOT NULL REFERENCES module(id),
  leaf TEXT REFERENCES leaf(id), information TEXT NOT NULL, original BLOB NOT NULL,
  support BLOB, original_name TEXT NOT NULL, sha TEXT NOT NULL, support_sha TEXT, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS registration (
  id TEXT PRIMARY KEY, photo TEXT NOT NULL REFERENCES photo(id),
  body TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS assembly (
  id TEXT PRIMARY KEY, module TEXT NOT NULL REFERENCES module(id),
  settings TEXT NOT NULL, versions TEXT NOT NULL, title TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS receipt (
  id TEXT PRIMARY KEY, assembly TEXT NOT NULL REFERENCES assembly(id), report TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS finding (
  id TEXT PRIMARY KEY, module TEXT NOT NULL REFERENCES module(id), title TEXT NOT NULL,
  operation TEXT NOT NULL, result TEXT NOT NULL, inputs TEXT NOT NULL, preview BLOB, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handover (
  id TEXT PRIMARY KEY, module TEXT NOT NULL REFERENCES module(id),
  work_card TEXT NOT NULL, candidates TEXT NOT NULL, adopted TEXT NOT NULL,
  title TEXT NOT NULL, created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handover_run (
  id TEXT PRIMARY KEY, handover TEXT NOT NULL REFERENCES handover(id),
  report TEXT NOT NULL, created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS photo_module ON photo(module, created);
CREATE INDEX IF NOT EXISTS assembly_module ON assembly(module, created);
CREATE INDEX IF NOT EXISTS receipt_assembly ON receipt(assembly);
CREATE INDEX IF NOT EXISTS handover_module ON handover(module, created);
CREATE INDEX IF NOT EXISTS handover_run_handover ON handover_run(handover);
"""
MAX_MODULE_STORAGE = 240 * 1024**2
MAX_REGISTRATIONS = 18
MAX_ASSEMBLIES = 45
MAX_RECEIPTS = 45
MAX_FINDINGS = 80
MAX_HANDOVERS = 40
MAX_HANDOVER_RUNS = 60


def digest(raw):
    return sha256(raw).hexdigest() if raw is not None else None


def pack(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",",":"), allow_nan=False)


def unpack(item, field):
    return json.loads(item[field])


class Absent(LookupError):
    """The requested record does not occur on the current module."""


class Store:
    def __init__(self, path):
        self.path=Path(path)/"flipleaf.sqlite"
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as handle:
            handle.execute("PRAGMA journal_mode=WAL")
            handle.executescript(SCHEMA)

    @contextmanager
    def db(self, write=False):
        opened=sqlite3.connect(self.path,timeout=8)
        opened.row_factory=sqlite3.Row
        opened.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                opened.execute("BEGIN IMMEDIATE")
            yield opened
            opened.commit()
        except BaseException:
            opened.rollback()
            raise
        finally:
            opened.close()

    def health(self):
        with self.db() as handle:
            handle.execute("SELECT 1").fetchone()

    def add_module(self,data):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            if handle.execute("SELECT count(*) FROM module").fetchone()[0] >= MAX_MODULES:
                raise InputError("The module library reached capacity.")
            handle.execute("INSERT INTO module VALUES(?,?,?)",(identity,pack(data.payload()),now_iso()))
        return identity

    def modules(self):
        with self.db() as handle:
            rows=handle.execute("SELECT * FROM module ORDER BY rowid DESC").fetchall()
        return [{"id":row["id"],"created":row["created"],**unpack(row,"body")} for row in rows]

    def module(self, identity):
        record_id(identity,"module")
        with self.db() as handle:
            row=handle.execute("SELECT * FROM module WHERE id=?",(identity,)).fetchone()
        if row is None:
            raise Absent("The chosen module is no longer in the library.")
        values=unpack(row,"body")
        return Module.read(values,synthetic=values["synthetic"])

    def add_leaf(self,module, data):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            existing=handle.execute("SELECT serial FROM leaf WHERE module=?",(module,)).fetchall()
            if len(existing) >= MAX_LEAVES:
                raise InputError("This module reached its physical leaf inventory limit.")
            if data.serial in {row[0] for row in existing}:
                raise InputError("A physical leaf with this serial already exists.")
            handle.execute("INSERT INTO leaf VALUES(?,?,?,?,?)",(identity,module,data.serial,pack(data.payload()),now_iso()))
        return identity

    def leaves(self,module):
        with self.db() as handle:
            rows=handle.execute("SELECT * FROM leaf WHERE module=? ORDER BY serial",(module,)).fetchall()
        return [{"id":item["id"],"created":item["created"],**unpack(item,"data")} for item in rows]

    def leaf(self,module, identity):
        record_id(identity,"leaf")
        with self.db() as handle:
            row=handle.execute("SELECT * FROM leaf WHERE module=? AND id=?",(module,identity)).fetchone()
        if not row:
            raise Absent("This leaf does not belong to the current module.")
        return {"id":row["id"],"created":row["created"],**unpack(row,"data")}

    @staticmethod
    def make_frame(original,support,metadata):
        subjects={"leaf":"leaf-face","stop":"installed-stop","motion":"installed-stop","art":"target-art"}
        values={"name":metadata.title,"specimen_kind":subjects[metadata.kind],"specimen_part":"whole-specimen",
                "notes":metadata.notes,"captured_at":metadata.moment}
        return from_upload(BytesIO(original),values,BytesIO(support) if support else None)

    def add_photo(self,module,photo,source,support,name,leaf_id):
        if photo.kind=="leaf":
            leaf=self.leaf(module,leaf_id)
            if leaf["serial"] != photo.serial:
                raise InputError("The original serial must agree with the physical leaf record.")
        elif leaf_id:
            raise InputError("Only an isolated leaf photograph binds to a physical leaf inventory item.")
        self.make_frame(source,support,photo)
        file_name=basename(name)
        identity=uuid4().hex
        with self.db(write=True) as handle:
            stats=handle.execute(
                "SELECT count(*),COALESCE(sum(length(original)+ifnull(length(support),0)),0),"
                "count(CASE WHEN json_extract(information,'$.kind')='art' THEN 1 END) FROM photo WHERE module=?",
                (module,)).fetchone()
            if stats[0]>=MAX_SCANS or stats[1]+len(source)+len(support or b"")>MAX_MODULE_STORAGE:
                raise InputError("This module reached its original evidence capacity.")
            if photo.kind=="art" and stats[2]>=MAX_ART:
                raise InputError("This module reached its artwork library limit.")
            handle.execute("INSERT INTO photo VALUES(?,?,?,?,?,?,?,?,?,?)",(
                identity,module,leaf_id,pack(photo.payload()),source,support,file_name,digest(source),digest(support),now_iso()))
        return identity

    @staticmethod
    def photo_info(row):
        return {"id":row["id"],"module":row["module"],"leaf":row["leaf"],"data":unpack(row,"information"),
                "original_name":row["original_name"],"source_sha256":row["sha"],"support_sha256":row["support_sha"],
                "created":row["created"]}

    def photos(self,module):
        with self.db() as handle:
            rows=handle.execute(
                "SELECT id,module,leaf,information,original_name,sha,support_sha,created FROM photo WHERE module=? ORDER BY rowid",
                (module,)).fetchall()
        return [self.photo_info(row) for row in rows]

    def photo(self,module,identity,raw=False):
        record_id(identity,"original")
        with self.db() as handle:
            row=handle.execute("SELECT * FROM photo WHERE module=? AND id=?",(module,identity)).fetchone()
        if row is None:
            raise Absent("This original does not belong to the current module.")
        out=self.photo_info(row)
        return out | {"original":row["original"],"support":row["support"]} if raw else out

    def material(self,module,identity,details=None):
        model=details or self.module(module)
        photo=self.photo(module,identity,raw=True)
        capture=Capture.read(photo["data"],model)
        frame=self.make_frame(photo.pop("original"),photo.pop("support"),capture)
        return photo,capture,frame

    def keep_registration(self,photo,body):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            count=handle.execute("SELECT count(*) FROM registration WHERE photo=?",(photo,)).fetchone()[0]
            if count>=MAX_REGISTRATIONS:
                raise InputError("This photo reached its registration version limit.")
            handle.execute("INSERT INTO registration VALUES(?,?,?,?)",(identity,photo,pack(body),now_iso()))
        return identity

    def registrations(self,photo):
        with self.db() as handle:
            rows=handle.execute("SELECT * FROM registration WHERE photo=? ORDER BY rowid DESC",(photo,)).fetchall()
        return [{"id":row["id"],"created":row["created"],**unpack(row,"body")} for row in rows]

    def registration(self,photo,identity=None):
        if identity:
            record_id(identity,"registration")
        chosen=next((row for row in self.registrations(photo) if not identity or row["id"]==identity),None)
        if chosen is None:
            raise Absent("Mark the physical registration corners in that original first.")
        return chosen

    def keep_assembly(self,module,data,versions):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            used=handle.execute("SELECT count(*) FROM assembly WHERE module=?",(module,)).fetchone()[0]
            if used>=MAX_ASSEMBLIES:
                raise InputError("This module reached its retained order limit.")
            handle.execute("INSERT INTO assembly VALUES(?,?,?,?,?,?)",
                           (identity,module,pack(data.payload()),pack(versions),data.title,now_iso()))
        return identity

    def assemblies(self,module):
        with self.db() as handle:
            rows=handle.execute("SELECT id,title,created FROM assembly WHERE module=? ORDER BY rowid DESC",(module,)).fetchall()
        return [dict(row) for row in rows]

    def assembly(self,module,identity,details=None):
        record_id(identity,"assembly")
        with self.db() as handle:
            row=handle.execute("SELECT * FROM assembly WHERE module=? AND id=?",(module,identity)).fetchone()
        if row is None:
            raise Absent("No retained order with that ID belongs to the module.")
        controls=Assembly.read(unpack(row,"settings"),details or self.module(module))
        return {"id":row["id"],"title":row["title"],"created":row["created"],"data":controls,"versions":unpack(row,"versions")}

    def confirm(self, assembly, data):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            used=handle.execute("SELECT count(*) FROM receipt WHERE assembly=?",(assembly,)).fetchone()[0]
            if used>=MAX_RECEIPTS:
                raise InputError("This order reached its stop receipt limit.")
            handle.execute("INSERT INTO receipt VALUES(?,?,?,?)",(identity,assembly,pack(data),now_iso()))
        return identity

    def receipts(self,assembly):
        with self.db() as handle:
            rows=handle.execute("SELECT * FROM receipt WHERE assembly=? ORDER BY rowid DESC",(assembly,)).fetchall()
        return [{"id":row["id"],"created":row["created"],**unpack(row,"report")} for row in rows]

    def finding(self,module,identity):
        record_id(identity,"diagnostic finding")
        with self.db() as handle:
            row=handle.execute("SELECT * FROM finding WHERE module=? AND id=?",(module,identity)).fetchone()
        if not row:
            raise Absent("This diagnostic record is not on the module.")
        return {name:row[name] for name in ("id","title","operation","created","preview")} | {
            "result":unpack(row,"result"),"inputs":unpack(row,"inputs")}

    def findings(self,module):
        with self.db() as handle:
            rows=handle.execute("SELECT id,title,operation,created FROM finding WHERE module=? ORDER BY rowid DESC",
                                (module,)).fetchall()
        return [dict(row) for row in rows]

    def keep_finding(self,module,name,action,inputs,result,preview):
        title=text_value(name,"Diagnostic title",96)
        identity=uuid4().hex
        with self.db(write=True) as handle:
            count=handle.execute("SELECT count(*) FROM finding WHERE module=?",(module,)).fetchone()[0]
            if count>=MAX_FINDINGS:
                raise InputError("This module reached its diagnostic finding limit.")
            handle.execute("INSERT INTO finding VALUES(?,?,?,?,?,?,?,?)",
                           (identity,module,title,action,pack(result),pack(inputs),preview,now_iso()))
        return identity

    def import_photos(self,module,originals):
        incoming_bytes=sum(len(item["original"])+len(item["support"] or b"") for item in originals)
        new_art=sum(item["capture"].kind=="art" for item in originals)
        created=now_iso()
        result=[]
        with self.db(write=True) as handle:
            current=handle.execute(
                "SELECT count(*),COALESCE(sum(length(original)+ifnull(length(support),0)),0),"
                "count(CASE WHEN json_extract(information,'$.kind')='art' THEN 1 END)"
                " FROM photo WHERE module=?",(module,)).fetchone()
            if current[0]+len(originals)>MAX_SCANS or current[1]+incoming_bytes>MAX_MODULE_STORAGE or current[2]+new_art>MAX_ART:
                raise InputError("This batch would exceed the module's original evidence capacity.")
            for row in originals:
                identifier=uuid4().hex
                handle.execute("INSERT INTO photo VALUES(?,?,?,?,?,?,?,?,?,?)",(
                    identifier,module,row["leaf"],pack(row["capture"].payload()),row["original"],row["support"],
                    row["file"],row["source_sha256"],row["support_sha256"],created))
                if row["registration"] is not None:
                    handle.execute("INSERT INTO registration VALUES(?,?,?,?)",(uuid4().hex,identifier,pack(row["registration"]),created))
                result.append(identifier)
        return result

    def keep_handover(self,module,work_card,candidates,adopted):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            used=handle.execute("SELECT count(*) FROM handover WHERE module=?",(module,)).fetchone()[0]
            if used>=MAX_HANDOVERS:
                raise InputError("This module reached its sign handover limit.")
            handle.execute("INSERT INTO handover (id,module,work_card,candidates,adopted,title,created) VALUES(?,?,?,?,?,?,?)",(
                identity,module,pack(work_card),pack(candidates),pack(adopted),work_card["title"],now_iso()))
        return identity

    def handovers(self,module):
        with self.db() as handle:
            rows=handle.execute("SELECT * FROM handover WHERE module=? ORDER BY rowid DESC",(module,)).fetchall()
        return [{"id":row["id"],"title":row["title"],"created":row["created"],
                 "work_card":unpack(row,"work_card"),"candidates":unpack(row,"candidates"),
                 "adopted":unpack(row,"adopted")} for row in rows]

    def handover(self,module,identity):
        record_id(identity,"sign handover")
        with self.db() as handle:
            row=handle.execute("SELECT * FROM handover WHERE module=? AND id=?",(module,identity)).fetchone()
        if row is None:
            raise Absent("No sign handover with that ID belongs to the module.")
        return {"id":row["id"],"title":row["title"],"created":row["created"],
                "work_card":unpack(row,"work_card"),"candidates":unpack(row,"candidates"),
                "adopted":unpack(row,"adopted")}

    def keep_handover_run(self,handover,report):
        identity=uuid4().hex
        with self.db(write=True) as handle:
            used=handle.execute("SELECT count(*) FROM handover_run WHERE handover=?",(handover,)).fetchone()[0]
            if used>=MAX_HANDOVER_RUNS:
                raise InputError("This handover reached its acceptance run limit.")
            handle.execute("INSERT INTO handover_run (id,handover,report,created) VALUES(?,?,?,?)",(identity,handover,pack(report),now_iso()))
        return identity

    def handover_runs(self,handover):
        with self.db() as handle:
            rows=handle.execute("SELECT * FROM handover_run WHERE handover=? ORDER BY rowid DESC",(handover,)).fetchall()
        return [{"id":row["id"],"created":row["created"],**unpack(row,"report")} for row in rows]
