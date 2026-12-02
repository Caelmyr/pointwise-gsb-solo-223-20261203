"""Smoke-check an ordinary generated assembly, fabrication PDF and independent witness."""
import json
import os
from urllib.request import Request,urlopen

url=os.environ.get("FLIPLEAF_URL","http://127.0.0.1:20626").rstrip("/")


def api(path,data=None,decode=True):
    body=None if data is None else json.dumps(data).encode()
    headers={"Content-Type":"application/json"} if body is not None else {}
    with urlopen(Request(url+path,data=body,headers=headers),timeout=25) as response:
        value=response.read()
    return json.loads(value) if decode else value


demo=api("/api/demo",{})
root=f"/api/modules/{demo['id']}/assemblies/{demo['order']}"
report=api(root)
assert report["synthesis"]["known_intact"]==6
assert report["synthesis"]["stops"][0]["lower"]["serial"]=="F05"
proof=api(root+"/export/pdf?slots=0,1",decode=False)
assert proof.startswith(b"%PDF")
actual=[{"station":int(i),"photo":key} for i,key in demo["witnesses"].items()]
receipt=api(root+"/receipt",{"title":"Ordinary smoke","frames":actual,"counter":{"points":demo["counter_marks"]}})["receipt"]
assert receipt["status"]=="verified",receipt["affected"]
print(json.dumps({"module":demo["id"],"order":demo["order"],"receipt":receipt["id"],
                  "ordinary_stops":6,"duplex_bytes":len(proof)}))
