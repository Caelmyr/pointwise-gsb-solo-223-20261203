"use strict";

const q = (locator) => document.querySelector(locator);
const all = (locator) => [...document.querySelectorAll(locator)];
const make = (tag, content) => Object.assign(document.createElement(tag), content == null ? {} : {textContent:content});
const mf = q("#measure-form");
const context = {page:null, modules:[], capture:null, current:null, stop:0, mode:"source", points:[], registering:false,
  operations:{}, imageUrl:null};
const fieldModes = {
  native:["capture","position"], position:["capture","position"], pivot:["capture"], border:["capture"],
  aperture:["capture"], serial:["capture"], counter:["capture"], witness:["capture","assembly","station"],
  recognize:["assembly","station"], motion:["captures"], optics:["capture","second","check"], print:["assembly"],
  targets:["assembly"], contacts:["assembly"], "half-art":["capture"], "face-compare":["capture","second"], "seam":["assembly","station"],
  axis:["capture"], tongue:["capture"], silhouette:["capture"], window:["capture"], "window-timeline":["captures"],
};

async function request(path, data, options = {}) {
  const props = {};
  if (data !== undefined) {
    props.method = "POST";
    props.body = data instanceof FormData ? data : JSON.stringify(data);
    if (!(data instanceof FormData)) props.headers = {"Content-Type":"application/json"};
  }
  const online = await fetch(path,props);
  if (!online.ok) {
    const payload = await online.json().catch(() => ({}));
    throw new Error(payload.error || `Request failed (HTTP ${online.status}).`);
  }
  return options.blob ? online.blob() : online.json();
}
const submitted = form => Object.fromEntries(new FormData(form));
const text = (name,value) => { q(name).textContent = value; };
function message(value,bad=false) { text("#status",value); q("#status").classList.toggle("bad",bad); }
function on(target,event,fn) {
  target.addEventListener(event, async e => {
    if (event === "submit") e.preventDefault();
    try { await fn(e); }
    catch (warning) { message(warning.message,true); }
  });
}
function modulePath(suffix="") {
  if (!context.page) throw new Error("Open or create a physical module.");
  return `/api/modules/${context.page.id}${suffix}`;
}
function capturePath(part) {
  if (!context.capture) throw new Error("Select an actual source photograph.");
  return modulePath(`/photos/${context.capture.id}${part ? "/" + part : ""}`);
}
function orderPath(part="") {
  if (!context.current) throw new Error("Select a retained physical order.");
  return modulePath(`/assemblies/${context.current.id}${part}`);
}
function photoRows() { return context.page.photos; }

function fill(select,choices,placeholder="Choose…") {
  const old = new Set([...select.selectedOptions].map(item => item.value));
  select.replaceChildren();
  if (!select.multiple) select.append(new Option(placeholder,""));
  for (const [id,name] of choices) select.append(new Option(name,id,false,old.has(id)));
}
function buildOptions() {
  const page=context.page;
  const slots=page.photos.filter(row=>["stop","motion"].includes(row.data.kind));
  const collections={
    photos:page.photos.map(v=>[v.id,v.data.title]),
    leaves:page.leaves.map(v=>[v.id,v.serial]),
    assemblies:page.assemblies.map(v=>[v.id,v.title]),
    stops:slots.map(v=>[v.id,v.data.title]),
    findings:page.findings.map(v=>[v.id,v.title]),
  };
  for (const element of all("[data-pick]")) fill(element,collections[element.dataset.pick]);
}
function fillOriginals() {
  const list=q("#photo-list");
  list.replaceChildren();
  for (const picture of photoRows()) {
    const token=make("button",picture.data.title);
    token.classList.toggle("chosen",context.capture?.id===picture.id);
    on(token,"click",()=>choosePhoto(picture.id));
    list.append(token);
  }
}
async function moduleChoices(prefer) {
  context.modules=(await request("/api/modules")).modules;
  fill(q("#module-select"),context.modules.map(row=>[row.id,row.name]),"Choose a module");
  if (prefer) q("#module-select").value=prefer;
}
function leafSlots(doc=null) {
  const zone=q("#order-slots");
  zone.replaceChildren();
  const known=context.page.leaves.map(leaf=>[leaf.id,leaf.serial]);
  for (let index=0;index<context.page.module.stations;index++) {
    const row=make("label");
    row.className="slot";
    const choice=make("select");
    choice.dataset.slot=index;
    fill(choice,known);
    if (doc?.route[index]?.leaf_id) choice.value=doc.route[index].leaf_id;
    row.append(make("span",index),choice);
    zone.append(row);
  }
  if (doc) {
    const form=q("#order-form");
    form.elements.title.value=doc.title;
    form.elements.zero.value=doc.zero;
    form.elements.window_code.value=doc.window_code;
  }
}
function receiptSlots() {
  const zone=q("#receipt-selectors");
  zone.replaceChildren();
  for (let station=0;station<context.page.module.stations;station++) {
    const label=make("label");
    label.className="slot";
    const field=make("select");
    field.dataset.station=station;
    const allStops=photoRows().filter(row=>["stop","motion"].includes(row.data.kind));
    const first=allStops.filter(row=>row.data.station===station);
    const other=allStops.filter(row=>row.data.station!==station);
    fill(field,[...first,...other].map(item=>[item.id,item.data.title]),"No photo");
    label.append(make("span",station),field);
    zone.append(label);
  }
}
async function openModule(id,preserve=false) {
  const old=context.capture?.id;
  context.page=await request(`/api/modules/${id}`);
  context.current=null;
  context.capture=null;
  const item=context.page.module;
  q("#module-select").value=id;
  q("#synthetic").hidden=!item.synthetic;
  text("#module-physical",`${item.width_mm} × ${item.height_mm} mm · ${item.stations} positions`);
  q("#photo-form").dataset.module=id;
  buildOptions(); fillOriginals(); leafSlots(); receiptSlots();
  if (photoRows().length) await choosePhoto(preserve&&old ? old : photoRows()[0].id);
  else {
    q("#source-photo").hidden=true; q("#source-empty").hidden=false; q("#source-file").hidden=true;
  }
  if (context.page.assemblies.length) await chooseOrder(context.page.assemblies[0].id);
  else {
    q("#stop-image").hidden=true; q("#wheel-empty").hidden=false;
    q("#downloads").replaceChildren(); q("#stop-list").replaceChildren();
  }
  message(`Opened ${item.name}.`);
}
async function choosePhoto(id) {
  const data=await request(modulePath(`/photos/${id}`));
  context.capture=data.photo; context.points=[]; context.registering=false;
  text("#photo-heading",data.photo.data.title);
  text("#source-detail",data.registrations.length ? `${data.registrations.length} camera registration version(s)` : "Mark the physical corners before comparing.");
  q("#source-file").href=capturePath("source?download=yes");
  q("#source-file").hidden=false;
  mf.elements.namedItem("capture").value=id;
  fillOriginals();
  photoMode("source");
}
function photoMode(kind) {
  context.mode=kind;
  if (kind!=="source") context.registering=false;
  q("#source-photo").src=capturePath(kind);
  q("#source-photo").hidden=false;
  q("#source-empty").hidden=true;
  drawPoints();
}
function drawPoints() {
  const image=q("#source-photo"), layer=q("#source-marks");
  layer.replaceChildren();
  if (context.mode!=="source" || !image.naturalWidth) return;
  const first=image.getBoundingClientRect(), second=layer.getBoundingClientRect();
  context.points.forEach((at,index)=>{
    const number=make("span",index+1);
    number.className="point";
    number.style.left=`${first.left-second.left+at[0]/image.naturalWidth*first.width}px`;
    number.style.top=`${first.top-second.top+at[1]/image.naturalHeight*first.height}px`;
    layer.append(number);
  });
}
function imagePoint(event) {
  const photo=q("#source-photo"), box=photo.getBoundingClientRect();
  return [Math.floor((event.clientX-box.left)/box.width*photo.naturalWidth),
    Math.floor((event.clientY-box.top)/box.height*photo.naturalHeight)];
}
async function readPhoto(e) {
  if (context.mode!=="source") return;
  const coordinates=imagePoint(e);
  if (context.registering) {
    context.points.push(coordinates);
    drawPoints();
    if (context.points.length<4) return message(`Marked ${context.points.length} of 4. Continue clockwise.`);
    context.registering=false;
    const answer=await request(capturePath("register"),{corners:context.points});
    const supported=(100*answer.registration.covered_fraction).toFixed(1);
    text("#source-detail",`Saved physical camera map · ${supported}% coverage`);
    message("Registration kept.");
  } else {
    const read=await request(capturePath("probe"),{position:coordinates});
    text("#source-detail",`Original (${read.pixel.join(", ")}) · ${read.status} ${read.rgb ? " · RGB " + read.rgb.join(" / ") : ""}`);
  }
}
function actionLink(title,source) {
  const anchor=make("a",title);
  anchor.href=source; anchor.download="";
  return anchor;
}
function showStop(count) {
  if (!context.current) return;
  const max=context.page.module.stations;
  context.stop=(count+max)%max;
  const actual=context.current.synthesis.stops[context.stop];
  const panel=q("#stop-image");
  panel.src=orderPath(`/stop/${context.stop}`);
  panel.hidden=false; q("#wheel-empty").hidden=true;
  text("#stop-status",`Stop ${context.stop} · ${actual.joint_symbol || actual.status}`);
  text("#face-line",`Upper: ${actual.upper.serial} · ${actual.upper.label || "unread"}\nLower: ${actual.lower.serial} · ${actual.lower.label || "unread"}`);
  all(".stops button").forEach(b=>b.classList.toggle("active",Number(b.dataset.stop)===context.stop));
}
function showReceipt(data) {
  const body=q("#receipt-rows");
  setTable(body,data.rows.map(row=>({stop:row.expected_counter,status:row.status,upper:row.parts.upper.status,lower:row.parts.lower.status})));
}
function receiptHistory() {
  const area=q("#receipt-list");
  area.replaceChildren();
  q("#receipt-rows").replaceChildren();
  if (!context.current) return;
  for (const item of context.current.receipts) {
    const row=make("div");
    row.className="receipt";
    const button=make("button",`${item.title} · ${item.status}`);
    button.className="secondary";
    on(button,"click",()=>showReceipt(item));
    row.append(button,actionLink("ZIP",orderPath(`/receipts/${item.id}/archive`)),
      actionLink("Contact PDF",orderPath(`/receipts/${item.id}/contact/pdf`)));
    area.append(row);
  }
}
async function chooseOrder(id) {
  if (!id) return;
  context.current=await request(modulePath(`/assemblies/${id}`));
  q("#order-choice").value=id; q("#receipt-order").value=id;
  mf.elements.assembly.value=id;
  const station=q("#stop-list");
  station.replaceChildren();
  for (const row of context.current.synthesis.stops) {
    const marker=make("button",`${row.station} · ${row.joint_symbol || "?"}`);
    marker.dataset.stop=row.station;
    on(marker,"click",()=>showStop(Number(marker.dataset.stop)));
    station.append(marker);
  }
  const downloads=q("#downloads");
  downloads.replaceChildren(...[["Duplex PDF","pdf"],["Stop CSV","csv"],["Evidence ZIP","zip"],["Wheel SVG","wheel"]]
    .map(([caption,kind])=>actionLink(caption,orderPath(`/export/${kind}`))),actionLink("Counter collar PDF",modulePath("/counter-collar/pdf")));
  receiptHistory(); leafSlots(context.current.assembly); showStop(0);
}
function asOrder() {
  const raw=submitted(q("#order-form"));
  const route=all("[data-slot]").map(slot=>{
    if (!slot.value) throw new Error(`Choose a physical leaf for slot ${slot.dataset.slot}.`);
    const faces=photoRows().filter(row=>row.leaf===slot.value);
    const top=faces.findLast(row=>row.data.side==="top");
    const lower=faces.findLast(row=>row.data.side==="next-bottom");
    if (!top || !lower) throw new Error("Bind both independent original faces on each selected leaf.");
    return {leaf_id:slot.value,top_capture:top.id,lower_capture:lower.id};
  });
  return {...raw,route};
}
function displayTab(name) {
  all("nav button").forEach(e=>e.classList.toggle("active",e.dataset.tab===name));
  all(".tab").forEach(x=>{x.hidden=x.id!==name;});
}
function setTable(container,rows) {
  container.replaceChildren();
  if (!rows.length) return;
  const fields=Object.keys(rows[0]);
  const table=make("table"), head=make("tr"), body=make("tbody");
  for (const name of fields) head.append(make("th",name));
  const thead=make("thead"); thead.append(head); table.append(thead);
  for (const row of rows) {
    const line=make("tr");
    for (const field of fields) line.append(make("td",row[field] ?? "—"));
    body.append(line);
  }
  table.append(body); container.append(table);
}
function measureFields() {
  const use=fieldModes[q("#operation").value]||[];
  all("[data-parameter]").forEach(e=>{e.hidden=!use.includes(e.dataset.parameter);});
}
function measurement() {
  const fields=submitted(mf), chosen=fieldModes[fields.operation]||[];
  const settings=fields.options ? JSON.parse(fields.options) : {};
  if (!settings || Array.isArray(settings) || typeof settings!=="object") throw new Error("Enter a JSON object for settings.");
  for (const key of ["capture","second","assembly","check","station"]) {
    if (chosen.includes(key)&&fields[key]) settings[key]=key==="station" ? Number(fields[key]) : fields[key];
  }
  if (chosen.includes("position")&&fields.position) settings.position=JSON.parse(fields.position);
  if (chosen.includes("captures")) settings.captures=[...mf.elements.captures.selectedOptions].map(item=>item.value);
  return {title:fields.title || context.operations[fields.operation],operation:fields.operation,options:settings};
}
function diagnosticGraphic(url) {
  const board=q("#diagnostic-image");
  if (context.imageUrl) URL.revokeObjectURL(context.imageUrl);
  context.imageUrl=null;
  if (url instanceof Blob) { context.imageUrl=URL.createObjectURL(url); board.src=context.imageUrl; }
  else if (url) board.src=url;
  board.hidden=!url;
}
function showMeasurement(raw,title) {
  text("#result-title",title);
  const box=q("#metrics"); box.replaceChildren();
  const observed=Object.entries(raw).filter(([,value])=>value!=null&&typeof value!=="object").slice(0,18);
  for (const [name,reading] of observed) box.append(make("p",`${name.replaceAll("_"," ")}: ${reading}`));
  text("#diagnostics-data",JSON.stringify(raw,null,2));
  q("#raw-out").hidden=false;
}
async function runMeasure(keep) {
  const info=measurement();
  if (keep) {
    const status=await request(modulePath("/findings"),info);
    const found=status.finding;
    showMeasurement(found.result,found.title);
    diagnosticGraphic(found.image ? modulePath(`/findings/${found.id}/image`) : null);
    context.page=await request(modulePath()); buildOptions();
    q("#select-finding").value=found.id;
    message("Finding kept with its original sources.");
  } else {
    const result=await request(modulePath("/measure"),info);
    showMeasurement(result.result,info.title);
    diagnosticGraphic(result.image ? await request(modulePath("/measure?image=yes"),info,{blob:true}) : null);
    message("Diagnostic complete.");
  }
}
async function saveBlob(blob,title) {
  const url=URL.createObjectURL(blob);
  actionLink(title,url).click();
  setTimeout(()=>URL.revokeObjectURL(url),2000);
}
on(q("#demo"),"click",async()=>{
  message("Generating the workshop originals…");
  const demo=await request("/api/demo",{});
  await moduleChoices(demo.id); await openModule(demo.id);
  q("#receipt-form [name=counter]").value=JSON.stringify(demo.counter_marks);
});
on(q("#module-select"),"change",e=>e.target.value&&openModule(e.target.value));
on(q("#new-module"),"click",()=>q("#module-modal").showModal());
on(q("#cancel-module"),"click",()=>q("#module-modal").close());
on(q("#module-form"),"submit",async e=>{
  const result=await request("/api/modules",submitted(e.currentTarget));
  q("#module-modal").close();
  await moduleChoices(result.id); await openModule(result.id);
});
for (const tab of all("nav button")) on(tab,"click",()=>displayTab(tab.dataset.tab));
for (const kind of ["source","registered","support"]) on(q(`#view-${kind}`),"click",()=>photoMode(kind));
on(q("#source-photo"),"load",drawPoints);
on(window,"resize",drawPoints);
on(q("#source-photo"),"click",readPhoto);
on(q("#register"),"click",()=>{
  photoMode("source"); context.points=[]; context.registering=true; drawPoints();
  message("Click upper left, upper right, lower right and lower left.");
});
on(q("#clear-registration"),"click",()=>{context.points=[];context.registering=false;drawPoints();});
on(q("#leaf-form"),"submit",async e=>{
  const form=e.currentTarget;
  await request(modulePath("/leaves"),submitted(form));
  form.reset(); await openModule(context.page.id,true);
});
on(q("#photo-form"),"submit",async e=>{
  const form=new FormData(e.currentTarget), fields=Object.fromEntries(form);
  delete fields.image; delete fields.support;
  if (fields.kind!=="leaf") {fields.leaf_id=null;delete fields.side;}
  const product=new FormData(); product.set("document",JSON.stringify(fields));
  for (const key of ["image","support"]) if (form.get(key)?.size) product.set(key,form.get(key));
  const answer=await request(modulePath("/photos"),product);
  await openModule(context.page.id,true); await choosePhoto(answer.photo.id);
});
on(q("#batch-form"),"submit",async e=>{
  const upload=new FormData(e.currentTarget);
  upload.set("action",e.submitter.value);
  const answer=await request(modulePath("/photo-import"),upload);
  text("#batch-result",`${answer.status} · ${answer.count} original photographs · ${answer.registered} registrations`);
  if (answer.status==="imported") await openModule(context.page.id,true);
});
for (const name of ["#order-choice","#receipt-order"]) on(q(name),"change",e=>chooseOrder(e.target.value));
on(q("#order-form"),"submit",async()=>{
  const saved=await request(modulePath("/assemblies"),asOrder());
  context.page=await request(modulePath());
  buildOptions(); await chooseOrder(saved.id);
  message("Physical order kept.");
});
on(q("#preview-order"),"click",async ()=>{
  const draft=asOrder();
  draft.title=draft.title || "Unsaved order";
  const check=await request(modulePath("/preview-order"),draft);
  text("#order-reading",`${check.synthesis.known_intact} known matching labels in ${check.synthesis.station_count} stops.`);
});
on(q("#art-print"),"submit",async e=>{
  const fields=submitted(e.currentTarget);
  const labels=fields.labels.split(",").map(x=>x.trim());
  const artwork=Object.fromEntries(photoRows().filter(row=>row.data.kind==="art").map(row=>[row.data.label,row.id]));
  const blob=await request(modulePath("/artwork-print"),{labels,artwork,printing:{paper:fields.paper,flip_type:fields.flip_type}},{blob:true});
  await saveBlob(blob,"replacement-artwork-duplex.pdf");
  message("Replacement artwork PDF ready.");
});
on(q("#prior"),"click",()=>showStop(context.stop-1));
on(q("#next"),"click",()=>showStop(context.stop+1));
on(q("#receipt-form"),"submit",async e=>{
  const fields=submitted(e.currentTarget);
  const frames=all("[data-station]").filter(row=>row.value).map(row=>({station:Number(row.dataset.station),photo:row.value}));
  const counter=fields.counter.trim() ? {points:JSON.parse(fields.counter)} : undefined;
  const result=await request(orderPath("/receipt"),{title:fields.title,frames,counter});
  await chooseOrder(context.current.id); showReceipt(result.receipt);
  message(`Receipt kept · ${result.receipt.status}.`);
});
on(q("#check-bundle"),"submit",async e=>{
  const value=await request("/api/archive/check",new FormData(e.currentTarget));
  message(`Bundle ${value.status} · ${value.rows.length} members.`,value.status!=="matches");
});
on(q("#operation"),"change",measureFields);
on(mf,"submit",()=>runMeasure(false));
on(q("#keep-finding"),"click",()=>runMeasure(true));
on(q("#select-finding"),"change",async e=>{
  if (!e.target.value) return;
  const item=(await request(modulePath(`/findings/${e.target.value}`))).finding;
  showMeasurement(item.result,item.title);
  diagnosticGraphic(item.image ? modulePath(`/findings/${item.id}/image`) : null);
});
on(q("#replay"),"click",async()=>{
  const active=q("#select-finding").value;
  if (!active) throw new Error("Choose a saved finding.");
  const result=await request(modulePath(`/findings/${active}/replay`),{});
  message(`Retained measurement ${result.status}.`);
});

async function start() {
  const operations=await request("/api/operations");
  context.operations=operations.operations;
  fill(q("#operation"),Object.entries(operations.operations));
  fill(q("#optics-check"),operations.camera_checks.map(item=>[item,item]));
  q("#operation").value="pivot"; measureFields();
  await moduleChoices();
  if (context.modules.length) await openModule(context.modules[0].id);
}
start().catch(error=>message(error.message,true));
