"""The guides page of a trip: upload files over tus, paste a link or text, read the pages, correct or delete them."""
from __future__ import annotations

import json
from html import escape
from typing import Any

from tripwright.platform.pages.layout import Frame, document
from tripwright.platform.pages.text import TEXT, guide_error

KINDS = ("sight", "food", "shop", "stay", "transport", "tip", "other")
STATES = ("waiting", "reading", "done", "failed")

# UTF-8 bytes, then base64: btoa alone refuses Chinese file names. Kept in a small script of its own so it can be tested
# against the server's tus header parser without a browser.
UTF8_SCRIPT = """function twUtf8Base64(s){var b=new TextEncoder().encode(s),x="";for(var i=0;i<b.length;i++){x+=String.fromCharCode(b[i]);}return btoa(x);}"""

# The page's tus 1.0 client (creation, HEAD resume, 8 MiB PATCH, 409 alignment, 423 backoff), its forms and polling.
# No dynamic text is ever written as HTML: only createElement and textContent.
GUIDE_SCRIPT = """(function(){
var app=document.querySelector("[data-guide-app]");
if(!app)return;
var tid=app.dataset.trip;
var words=JSON.parse(app.dataset.words);
var CHUNK=8*1024*1024;
var alertEl=app.querySelector("[data-guide-alert]");
var uploadList=app.querySelector("[data-guide-upload-list]");
var filesBox=app.querySelector("[data-guide-files]");
var filesEmpty=app.querySelector("[data-guide-files-empty]");
var pagesBox=app.querySelector("[data-guide-pages]");
var pagesEmpty=app.querySelector("[data-guide-pages-empty]");
var limitsEl=app.querySelector("[data-guide-limits]");
var searchEl=app.querySelector("[data-guide-search]");
var searchEmpty=app.querySelector("[data-guide-search-empty]");
var searchClear=app.querySelector("[data-guide-search-clear]");
var allPages=[];
var searchQuery="";
var pollTimer=null;
var loading=null;
var reloadWanted=false;
var lastSig=app.dataset.signature||"";
function el(tag,cls,text){var e=document.createElement(tag);if(cls)e.className=cls;if(text!==undefined&&text!==null)e.textContent=String(text);return e;}
function busy(button,on){if(button)button.disabled=!!on;}
function busyAll(node,on){if(node&&node.querySelectorAll)Array.prototype.forEach.call(node.querySelectorAll("button"),function(b){b.disabled=!!on;});}
function clear(node){while(node&&node.firstChild)node.removeChild(node.firstChild);}
function fill(text,values){
var out=String(text);
Object.keys(values||{}).forEach(function(k){out=out.split("{"+k+"}").join(String(values[k]));});
return out;
}
function stateLabel(s){return words.states[s]||s||"";}
function kindLabel(k){return words.kinds[k]||k||"";}
function errorText(code){return code?(words.errors[code]||code):"";}
function showAlert(text){
if(!alertEl)return;
if(text){alertEl.textContent=String(text);alertEl.hidden=false;}
else{alertEl.textContent="";alertEl.hidden=true;}
}
function signature(files){
return (files||[]).map(function(f){return [f.id,f.state,f.pages_done,f.pages_total,(f.error==null?"":f.error)].join(":");}).join("|");
}
function needsPolling(files){
return (files||[]).some(function(f){return f.state==="waiting"||f.state==="reading";});
}
function stopPoll(){if(pollTimer){clearTimeout(pollTimer);pollTimer=null;}}
function schedulePoll(){if(pollTimer)return;pollTimer=setTimeout(poll,3000);}
function storageGet(key){try{return localStorage.getItem(key);}catch(e){return null;}}
function storageSet(key,value){try{localStorage.setItem(key,value);}catch(e){}}
function storageRemove(key){try{localStorage.removeItem(key);}catch(e){}}
function delay(ms){return new Promise(function(resolve){setTimeout(resolve,ms);});}
function failure(response){
return response.json().catch(function(){return {};}).then(function(data){
var detail=data&&data.detail?data.detail:("HTTP "+response.status);
return new Error(detail);
});
}
function uploadKey(file){
return "tripwright.tus.v1:"+tid+":"+file.name+":"+file.size+":"+file.lastModified;
}
async function uploadFile(file,onState,onProgress){
if(!file.size){throw new Error(words.empty);}
var key=uploadKey(file);
var location=storageGet(key);
var offset=0;
if(location){
onState(words.resume);
var head=await fetch(location,{method:"HEAD",credentials:"same-origin",headers:{"Tus-Resumable":"1.0.0"}});
if(head.ok){
var got=parseInt(head.headers.get("Upload-Offset")||"0",10);
offset=isNaN(got)?0:got;
}else if(head.status===404||head.status===410){
storageRemove(key);location=null;
}else{
throw await failure(head);
}
}
if(!location){
var created=await fetch("/api/v1/trips/"+encodeURIComponent(tid)+"/uploads",{
method:"POST",credentials:"same-origin",
headers:{"Tus-Resumable":"1.0.0","Upload-Length":String(file.size),"Upload-Metadata":"filename "+twUtf8Base64(file.name)}
});
if(!created.ok){throw await failure(created);}
location=created.headers.get("Location")||created.headers.get("location");
if(!location){throw new Error(words.unknown);}
storageSet(key,location);
offset=0;
}
var attempts=0;
while(offset<file.size){
var end=Math.min(offset+CHUNK,file.size);
var part=file.slice(offset,end);
var answer=await fetch(location,{
method:"PATCH",credentials:"same-origin",
headers:{"Tus-Resumable":"1.0.0","Upload-Offset":String(offset),"Content-Type":"application/offset+octet-stream"},
body:part
});
if(answer.status===423){
attempts++;
if(attempts>8){throw await failure(answer);}
await delay(400*attempts);
continue;
}
if(answer.status===409){
var aligned=parseInt(answer.headers.get("Upload-Offset")||"",10);
if(isNaN(aligned)){throw await failure(answer);}
offset=aligned;attempts++;
if(attempts>8){throw await failure(answer);}
continue;
}
if(!answer.ok){throw await failure(answer);}
var next=parseInt(answer.headers.get("Upload-Offset")||"",10);
offset=isNaN(next)?end:next;
attempts=0;
onProgress(Math.round(offset/file.size*100));
}
storageRemove(key);
}
function uploadRow(file){
var li=el("li","upload-item");
li.dataset.fileName=file.name;
var head=el("div","upload-head");
var name=el("b",null,file.name);
var state=el("span","muted small",words.queued);
head.appendChild(name);head.appendChild(state);
var bar=document.createElement("progress");bar.max=100;bar.value=0;bar.hidden=true;
var error=el("p","alert","");error.hidden=true;
var retry=el("button","btn",words.retry);retry.type="button";retry.hidden=true;
li.appendChild(head);li.appendChild(bar);li.appendChild(error);li.appendChild(retry);
uploadList.appendChild(li);
function start(){
error.hidden=true;retry.hidden=true;bar.hidden=false;bar.value=0;state.textContent=words.queued;
uploadFile(file,function(text){state.textContent=text;},function(percent){
bar.value=percent;state.textContent=fill(words.sending,{percent:percent});
}).then(function(){
bar.value=100;state.textContent=words.done;
load().catch(function(){showAlert(words.pollError);});
}).catch(function(err){
var detail=err&&err.message?err.message:words.unknown;
state.textContent=words.failedLabel;
error.textContent=fill(words.failed,{detail:detail});
error.hidden=false;retry.hidden=false;bar.hidden=true;
});
}
retry.addEventListener("click",start);
start();
}
function addFiles(list){Array.prototype.forEach.call(list||[],function(file){uploadRow(file);});}
function renderFiles(files){
clear(filesBox);
if(filesEmpty)filesEmpty.hidden=!!(files&&files.length);
(files||[]).forEach(function(file){
var li=el("li");li.dataset.fileId=file.id;
var head=el("div","guide-file-head");
head.appendChild(el("b",null,file.name));
var meta=stateLabel(file.state)+" · "+fill(words.filesPages,{done:file.pages_done||0,total:file.pages_total||0});
head.appendChild(el("span","muted small",meta));
li.appendChild(head);
var code=file.error||"";
if(code){li.appendChild(el("p","alert",errorText(code)));}
var del=el("button","btn",words.deleteFile);del.type="button";del.dataset.guideFileDelete=file.id;
li.appendChild(del);
filesBox.appendChild(li);
});
}
function pageCard(page){
var card=el("article","guide-card");card.dataset.pageId=page.id;
if(page.image&&String(page.image).indexOf("/api/v1/guides/pages/")===0){
var img=document.createElement("img");img.className="guide-thumb";img.loading="lazy";img.src=page.image;img.alt=words.imageAlt;card.appendChild(img);
}
var meta=[fill(words.page,{n:page.n}),page.name||"",stateLabel(page.state)];
if(page.edited)meta.push(words.edited);
card.appendChild(el("p","muted small",meta.filter(Boolean).join(" · ")));
if(page.error){card.appendChild(el("p","alert",errorText(page.error)));}
var text=page.text||"";
if(text){card.appendChild(el("pre","guide-text",text));}
else{card.appendChild(el("p","muted",words.textEmpty));}
var finds=page.finds||[];
card.appendChild(el("h4",null,words.finds));
if(!finds.length){card.appendChild(el("p","muted small",words.noFinds));}
else{
var list=el("ul","guide-finds");
finds.forEach(function(find){
var li=el("li");
var head=el("span");
head.appendChild(el("b",null,find.name||""));
var sub=[find.city||"",kindLabel(find.kind)].filter(Boolean).join(" · ");
if(sub){head.appendChild(el("span","muted small"," "+sub));}
li.appendChild(head);
if(find.text){li.appendChild(el("small",null,find.text));}
var stops=find.stops||[];
if(stops.length){
var where=stops.map(function(stop){return [stop.date||"",stop.start||"",stop.what||""].filter(Boolean).join(" ");}).join(" · ");
li.appendChild(el("span","where",words.usedAt+" "+where));
}else{
li.appendChild(el("small",null,words.notUsed));
}
list.appendChild(li);
});
card.appendChild(list);
}
var details=el("details","guide-edit");
details.appendChild(el("summary",null,words.edit));
var form=el("form","fields");form.dataset.guideEdit="";form.dataset.pageId=page.id;
var label=el("label",null,words.body);
var area=document.createElement("textarea");area.name="text";area.rows=5;area.value=text;
label.appendChild(area);form.appendChild(label);
var editError=el("p","alert","");editError.dataset.guideEditError="";editError.setAttribute("role","alert");editError.hidden=true;
form.appendChild(editError);
var row=el("div");
var save=el("button","btn primary",words.save);row.appendChild(save);form.appendChild(row);
details.appendChild(form);card.appendChild(details);
var actions=el("div","btnrow");
if(page.state==="failed"){
var retry=el("button","btn",words.retryPage);retry.type="button";retry.dataset.guidePageRetry=page.id;actions.appendChild(retry);
}
var del=el("button","btn",words.deletePage);del.type="button";del.dataset.guidePageDelete=page.id;actions.appendChild(del);
card.appendChild(actions);
return card;
}
function pageMatches(page,q){
if(!q)return true;
var parts=[page.name||"",page.text||""];
(page.finds||[]).forEach(function(find){parts.push(find.name||"",find.city||"",find.text||"");});
return parts.join(" ").toLowerCase().indexOf(q)>=0;
}
function renderPages(pages){
allPages=pages||[];
var shown=allPages.filter(function(page){return pageMatches(page,searchQuery);});
clear(pagesBox);
if(pagesEmpty)pagesEmpty.hidden=!!allPages.length;
shown.forEach(function(page){pagesBox.appendChild(pageCard(page));});
var empty=!!searchQuery&&!!allPages.length&&!shown.length;
if(searchEmpty)searchEmpty.hidden=!empty;
if(searchClear)searchClear.hidden=!empty;
}
function applySearch(){
var q=searchQuery;
if(!allPages.length&&pagesBox){
var cards=Array.prototype.slice.call(pagesBox.querySelectorAll(".guide-card"));
var shown=0;
cards.forEach(function(card){var ok=!q||String(card.textContent||"").toLowerCase().indexOf(q)>=0;card.hidden=!ok;if(ok)shown++;});
var empty=!!q&&!!cards.length&&!shown;
if(searchEmpty)searchEmpty.hidden=!empty;
if(searchClear)searchClear.hidden=!empty;
return;
}
renderPages(allPages);
}
function renderLimits(limits,pagesCount){
if(!limitsEl)return;
var total=limits.trip_pages||0;
var used=limits.trip_pages_left!=null?Math.max(0,total-limits.trip_pages_left):pagesCount;
var mb=Math.round((limits.file_bytes||0)/(1024*1024));
limitsEl.textContent=fill(words.limits,{used:used,total:total,mb:mb});
}
function renderOverview(data){
showAlert("");
var files=data.files||[],pages=data.pages||[];
renderFiles(files);renderPages(pages);renderLimits(data.limits||{},pages.length);
lastSig=signature(files);
if(needsPolling(files)){schedulePoll();}
}
function load(){
if(loading){reloadWanted=true;return loading;}
loading=fetch("/api/v1/trips/"+encodeURIComponent(tid)+"/guides",{credentials:"same-origin",headers:{"Accept":"application/json"}})
.then(function(r){if(!r.ok)throw new Error("HTTP "+r.status);return r.json();})
.then(function(data){renderOverview(data);})
.catch(function(){showAlert(words.pollError);throw new Error(words.pollError);});
var done=function(){
loading=null;
if(reloadWanted){reloadWanted=false;load().catch(function(){});}
};
loading.then(done,done);
return loading;
}
function poll(){
pollTimer=null;
fetch("/api/v1/trips/"+encodeURIComponent(tid)+"/guides?view=status",{credentials:"same-origin",headers:{"Accept":"application/json"}})
.then(function(r){if(!r.ok)throw new Error("HTTP "+r.status);return r.json();})
.then(function(status){
var files=status.files||[];
var sig=signature(files);
if(sig!==lastSig){
lastSig=sig;
load().catch(function(){schedulePoll();});
}else if(needsPolling(files)){
schedulePoll();
}
})
.catch(function(){schedulePoll();});
}
function doDelete(url,button){
showAlert("");
busy(button,true);
fetch(url,{method:"DELETE",credentials:"same-origin"})
.then(function(r){if(!r.ok)return failure(r).then(function(err){throw err;});return null;})
.then(function(){return load().catch(function(){showAlert(words.pollError);});})
.catch(function(err){showAlert(fill(words.deleteFailed,{detail:err&&err.message?err.message:words.unknown}));})
.then(function(){busy(button,false);});
}
function doRetry(pid,button){
showAlert("");
busy(button,true);
fetch("/api/v1/guides/pages/"+encodeURIComponent(pid)+"/retry",{method:"POST",credentials:"same-origin"})
.then(function(r){if(!r.ok)return failure(r).then(function(err){throw err;});return r.json();})
.then(function(){return load().catch(function(){showAlert(words.pollError);});})
.catch(function(err){showAlert(fill(words.retryFailed,{detail:err&&err.message?err.message:words.unknown}));})
.then(function(){busy(button,false);});
}
app.addEventListener("click",function(e){
var target=e.target;
if(!target||!target.closest)return;
var fileBtn=target.closest("[data-guide-file-delete]");
if(fileBtn){doDelete("/api/v1/guides/files/"+encodeURIComponent(fileBtn.dataset.guideFileDelete),fileBtn);return;}
var pageBtn=target.closest("[data-guide-page-delete]");
if(pageBtn){doDelete("/api/v1/guides/pages/"+encodeURIComponent(pageBtn.dataset.guidePageDelete),pageBtn);return;}
var retryBtn=target.closest("[data-guide-page-retry]");
if(retryBtn){doRetry(retryBtn.dataset.guidePageRetry,retryBtn);return;}
});
app.addEventListener("submit",function(e){
var form=e.target;
if(!form||!form.matches)return;
if(form.matches("[data-guide-link]")||form.matches("[data-guide-text]")){
e.preventDefault();
var isLink=form.matches("[data-guide-link]");
var field=form.querySelector(isLink?"input[name=url]":"textarea[name=text]");
var box=form.querySelector("[data-guide-error]");
var value=field?field.value.trim():"";
if(!value)return;
if(box){box.hidden=true;box.textContent="";}
var body=isLink?{url:value}:{text:value};
busyAll(form,true);
fetch("/api/v1/trips/"+encodeURIComponent(tid)+"/guides/text",{
method:"POST",credentials:"same-origin",headers:{"Content-Type":"application/json","Accept":"application/json"},body:JSON.stringify(body)
}).then(function(r){
if(!r.ok)return failure(r).then(function(err){throw err;});
return r.json();
}).then(function(){
if(field)field.value="";
load().catch(function(){});
}).catch(function(err){
if(box){box.textContent=err&&err.message?err.message:words.unknown;box.hidden=false;}
}).then(function(){busyAll(form,false);});
return;
}
if(form.matches("[data-guide-edit]")){
e.preventDefault();
var area=form.querySelector("textarea[name=text]");
var errBox=form.querySelector("[data-guide-edit-error]");
var pid=form.dataset.pageId;
if(errBox){errBox.hidden=true;errBox.textContent="";}
busyAll(form,true);
fetch("/api/v1/guides/pages/"+encodeURIComponent(pid),{
method:"PATCH",credentials:"same-origin",headers:{"Content-Type":"application/json","Accept":"application/json"},
body:JSON.stringify({text:area?area.value:""})
}).then(function(r){
if(!r.ok)return failure(r).then(function(err){throw err;});
return r.json();
}).then(function(){
load().catch(function(){});
}).catch(function(err){
if(errBox){errBox.textContent=err&&err.message?err.message:words.unknown;errBox.hidden=false;}
}).then(function(){busyAll(form,false);});
}
});
var input=app.querySelector("[data-guide-files-input]");
if(input){input.addEventListener("change",function(){addFiles(input.files);input.value="";});}
if(searchEl){searchEl.addEventListener("input",function(){searchQuery=String(searchEl.value||"").trim().toLowerCase();applySearch();});}
if(searchClear){searchClear.addEventListener("click",function(){if(searchEl)searchEl.value="";searchQuery="";applySearch();if(searchEl)searchEl.focus();});}
var drop=app.querySelector("[data-guide-drop]");
if(drop){
["dragenter","dragover"].forEach(function(name){drop.addEventListener(name,function(e){e.preventDefault();drop.classList.add("dragover");});});
["dragleave","drop"].forEach(function(name){drop.addEventListener(name,function(e){e.preventDefault();drop.classList.remove("dragover");});});
drop.addEventListener("drop",function(e){
if(e.dataTransfer&&e.dataTransfer.files&&e.dataTransfer.files.length){addFiles(e.dataTransfer.files);}
});
}
if(app.dataset.watch==="1"){schedulePoll();}
if(typeof window!=="undefined"&&window.__twGuideTestHook){window.__twGuideTestHook({load:load,showAlert:showAlert,doDelete:doDelete,uploadFile:uploadFile});}
})();"""


def _errors(lang: str) -> dict[str, str]:
    column = 0 if lang == "zh" else 1
    return {key[len("guide.error."):]: pair[column] for key, pair in TEXT.items() if key.startswith("guide.error.")}


def _template(frame: Frame, key: str, *names: str) -> str:
    return frame.say(key, **{name: "{" + name + "}" for name in names})


def words(frame: Frame) -> dict[str, Any]:
    say = frame.say
    return {
        "states": {state: say(f"guides.state.{state}") for state in STATES},
        "kinds": {kind: say(f"guides.kind.{kind}") for kind in KINDS},
        "errors": _errors(frame.lang),
        "queued": say("guides.upload.queued"),
        "sending": _template(frame, "guides.upload.sending", "percent"),
        "resume": say("guides.upload.resume"),
        "done": say("guides.upload.done"),
        "failedLabel": say("guides.upload.failedLabel"),
        "failed": _template(frame, "guides.upload.failed", "detail"),
        "retry": say("guides.upload.retry"),
        "empty": say("guides.upload.empty"),
        "unknown": say("guides.upload.unknown"),
        "filesPages": _template(frame, "guides.files.pages", "done", "total"),
        "deleteFile": say("guides.files.delete"),
        "page": _template(frame, "guides.pages.page", "n"),
        "body": say("guides.pages.body"),
        "edit": say("guides.pages.edit"),
        "save": say("guides.pages.save"),
        "deletePage": say("guides.pages.delete"),
        "retryPage": say("guides.pages.retry"),
        "textEmpty": say("guides.pages.textempty"),
        "edited": say("guides.pages.edited"),
        "finds": say("guides.pages.finds"),
        "noFinds": say("guides.pages.nofinds"),
        "usedAt": say("guides.pages.used_at"),
        "notUsed": say("guides.pages.not_used"),
        "imageAlt": say("guides.pages.image"),
        "limits": _template(frame, "guides.limits", "used", "total", "mb"),
        "deleteFailed": _template(frame, "guides.delete.failed", "detail"),
        "retryFailed": _template(frame, "guides.retry.failed", "detail"),
        "pollError": say("guides.poll.error"),
    }


def _state_label(frame: Frame, state: Any) -> str:
    name = str(state or "")
    return frame.say(f"guides.state.{name}") if name in STATES else name


def _error_text(frame: Frame, code: Any) -> str:
    name = str(code or "")
    return (guide_error(frame.lang, name) or name) if name else ""


def _signature(files: list[dict[str, Any]]) -> str:
    def text(value: Any) -> str:
        return "" if value is None else str(value)

    return "|".join(":".join(text(file.get(key)) for key in ("id", "state", "pages_done", "pages_total", "error")) for file in files)


def _file_item(frame: Frame, file: dict[str, Any]) -> str:
    say = frame.say
    fid = escape(str(file.get("id") or ""))
    meta = (f'{escape(_state_label(frame, file.get("state")))} · '
            f'{say("guides.files.pages", done=int(file.get("pages_done") or 0), total=int(file.get("pages_total") or 0))}')
    error_code = file.get("error")
    error = f'<p class="alert" role="alert">{escape(_error_text(frame, error_code))}</p>' if error_code else ""
    return (
        f'<li data-file-id="{fid}"><div class="guide-file-head"><b>{escape(str(file.get("name") or ""))}</b>'
        f'<span class="muted small">{meta}</span></div>{error}'
        f'<button class="btn" type="button" data-guide-file-delete="{fid}">{say("guides.files.delete")}</button></li>'
    )


def _page_card(frame: Frame, page: dict[str, Any]) -> str:
    say = frame.say
    pid = escape(str(page.get("id") or ""))
    image = str(page.get("image") or "")
    picture = (f'<img class="guide-thumb" src="{escape(image)}" alt="{say("guides.pages.image")}" loading="lazy">'
               if image.startswith("/api/v1/guides/pages/") else "")
    meta = [say("guides.pages.page", n=int(page.get("n") or 0)), str(page.get("name") or ""),
            _state_label(frame, page.get("state"))]
    if page.get("edited"):
        meta.append(say("guides.pages.edited"))
    error = (f'<p class="alert" role="alert">{escape(_error_text(frame, page.get("error")))}</p>'
             if page.get("error") else "")
    body = str(page.get("text") or "")
    text = f'<pre class="guide-text">{escape(body)}</pre>' if body else f'<p class="muted">{say("guides.pages.textempty")}</p>'
    finds = page.get("finds") or []
    found_rows = []
    for find in finds:
        stops = find.get("stops") or []
        if stops:
            where = " · ".join(" ".join(part for part in (str(stop.get("date") or ""), str(stop.get("start") or ""),
                                                           str(stop.get("what") or "")) if part) for stop in stops)
            used = f'<span class="where">{escape(say("guides.pages.used_at") + " " + where)}</span>'
        else:
            used = f'<small>{escape(say("guides.pages.not_used"))}</small>'
        kind = str(find.get("kind") or "")
        kind_text = say(f"guides.kind.{kind}") if kind in KINDS else kind
        sub = " · ".join(part for part in (str(find.get("city") or ""), kind_text) if part)
        sub_html = f' <span class="muted small">{escape(sub)}</span>' if sub else ""
        found_rows.append(
            f'<li><span><b>{escape(str(find.get("name") or ""))}</b>{sub_html}'
            f'<small>{escape(str(find.get("text") or ""))}</small></span>{used}</li>'
        )
    found_html = (f'<ul class="guide-finds">{"".join(found_rows)}</ul>' if found_rows
                  else f'<p class="muted small">{say("guides.pages.nofinds")}</p>')
    retry = (f'<button class="btn" type="button" data-guide-page-retry="{pid}">{say("guides.pages.retry")}</button>'
             if page.get("state") == "failed" else "")
    return (
        f'<article class="guide-card" data-page-id="{pid}">{picture}'
        f'<p class="muted small">{escape(" · ".join(part for part in meta if part))}</p>{error}{text}'
        f'<h4>{say("guides.pages.finds")}</h4>{found_html}'
        f'<details class="guide-edit"><summary>{say("guides.pages.edit")}</summary>'
        f'<form class="fields" data-guide-edit data-page-id="{pid}"><label>{say("guides.pages.body")}'
        f'<textarea name="text" rows="5">{escape(body)}</textarea></label>'
        f'<p class="alert" data-guide-edit-error role="alert" hidden></p>'
        f'<div><button class="btn primary">{say("guides.pages.save")}</button></div></form></details>'
        f'<div class="btnrow">{retry}'
        f'<button class="btn" type="button" data-guide-page-delete="{pid}">{say("guides.pages.delete")}</button></div></article>'
    )


def render_guides(frame: Frame, trip_id: str, overview: dict[str, Any], *, trip_title: str = "",
                  plans_on: bool = False) -> str:
    """The guides of one trip as the server first draws them; the script keeps them current."""
    say = frame.say
    tid = escape(trip_id)
    files = overview.get("files") or []
    pages = overview.get("pages") or []
    limits = overview.get("limits") or {}
    total_pages = int(limits.get("trip_pages") or 0)
    left_pages = limits.get("trip_pages_left")
    used_pages = max(0, total_pages - int(left_pages)) if left_pages is not None else len(pages)
    file_mb = int(round(int(limits.get("file_bytes") or 0) / (1024 * 1024)))
    words_json = escape(json.dumps(words(frame), ensure_ascii=False), quote=True)
    watching = any(file.get("state") in ("waiting", "reading") for file in files)
    plan_button = (f'<a class="btn" href="/trips/{tid}#plan">{say("guides.plan")}</a>' if plans_on else "")
    return document(
        frame,
        f'{say("guides.title")} · {trip_title} · TripWright' if trip_title else f'{say("guides.title")} · TripWright',
        f'<p class="crumb guide-crumb"><a href="/trips/{tid}">{say("guides.back")}</a></p>'
        f'<div class="guide-hero"><h1>{say("guides.title")}</h1>{plan_button}</div>'
        f'<section class="panel guide-section" data-guide-app data-trip="{tid}" data-watch="{"1" if watching else "0"}" '
        f'data-signature="{escape(_signature(files))}" data-words="{words_json}">'
        f'<p class="alert" data-guide-alert role="alert" hidden></p>'
        f'<section class="guide-upload"><h2>{say("guides.upload.title")}</h2>'
        f'<p class="muted small">{say("guides.upload.types")}</p>'
        f'<label class="dropzone" data-guide-drop><input id="guide-files" class="sr-only" data-guide-files-input type="file" multiple '
        f'accept=".jpg,.jpeg,.png,.webp,.heic,.pdf,.docx,.txt,.md,.zip,image/jpeg,image/png,image/webp,image/heic,application/pdf">'
        f'<span class="btn drop-button" aria-hidden="true">{say("guides.upload.choose")}</span>'
        f'<span class="muted small">{say("guides.upload.drop")}</span></label>'
        f'<ul class="uploads" data-guide-upload-list aria-live="polite"></ul></section>'
        f'<section class="guide-link"><h2>{say("guides.link.title")}</h2>'
        f'<form class="fields" data-guide-link><label>{say("guides.link.label")}'
        f'<input type="url" name="url" maxlength="2000" placeholder="https://" required></label>'
        f'<p class="muted small">{say("guides.link.note")}</p>'
        f'<p class="alert" data-guide-error role="alert" hidden></p>'
        f'<div><button class="btn primary">{say("guides.link.go")}</button></div></form></section>'
        f'<section class="guide-text-section"><h2>{say("guides.text.title")}</h2>'
        f'<form class="fields" data-guide-text><label>{say("guides.text.label")}'
        f'<textarea name="text" rows="4" required></textarea></label>'
        f'<p class="alert" data-guide-error role="alert" hidden></p>'
        f'<div><button class="btn primary">{say("guides.text.go")}</button></div></form></section>'
        f'<details class="guide-phone"><summary>{say("guides.phone.title")}</summary>'
        f'<p class="notice"><b>{say("guides.phone.unchecked")}</b></p>'
        f'<p>{say("guides.phone.iphone")}</p><p>{say("guides.phone.android")}</p>'
        f'<p class="muted small">{say("guides.phone.onebyone")}</p></details>'
        f'<section class="guide-section"><h2>{say("guides.files.title")}</h2>'
        f'<p class="muted small" data-guide-limits>{say("guides.limits", used=used_pages, total=total_pages, mb=file_mb)}</p>'
        f'<p class="muted" data-guide-files-empty{" hidden" if files else ""}>{say("guides.files.none")}</p>'
        f'<ul class="guide-files" data-guide-files>{"".join(_file_item(frame, file) for file in files)}</ul></section>'
        f'<section class="guide-search"><label>{say("guides.search.label")}'
        f'<input type="search" data-guide-search placeholder="{say("guides.search.eg")}" autocomplete="off"></label>'
        f'<p class="muted" data-guide-search-empty hidden>{say("guides.search.none")}</p>'
        f'<button class="btn" type="button" data-guide-search-clear hidden>{say("guides.search.clear")}</button></section>'
        f'<section class="guide-section"><h2>{say("guides.pages.title")}</h2>'
        f'<p class="muted" data-guide-pages-empty{" hidden" if pages else ""}>{say("guides.pages.none")}</p>'
        f'<div class="guide-pages" data-guide-pages>{"".join(_page_card(frame, page) for page in pages)}</div></section>'
        f'<script>{UTF8_SCRIPT}</script><script>{GUIDE_SCRIPT}</script>'
        f'</section>',
    )
