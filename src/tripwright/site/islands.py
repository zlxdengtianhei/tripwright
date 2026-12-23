"""Dual-deployment static interactive island compiler for TripWright PageDoc v1.

Compiles CompiledPage objects (fixed modules such as R-18 budget calculator,
personalized topic pages such as Vienna bouldering gyms, and the requirements &
evidence knowledge graph) into self-contained offline HTML pages that work
identically on GitHub Pages and official cloud short-link hosting.

Strict guarantees:
- Zero eval / new Function / remote CDN scripts (MCP Apps & WeChat CSP safe)
- Embedded JS runtime strictly < 12 KB gzipped (cent-for-cent identical to expr.py)
- Top <nav> auto-mounts pin_nav=True pages: fixed modules first; topics <=2 inline,
  >=3 collapsed into a drawer; backward compatible with share.yaml extra_links
- Responsive layout with zero horizontal overflow at 1920px, 1440px, and 390px
- Privacy-scanned via tripwright.site.privacy.scan_text() before output
"""
from __future__ import annotations

import gzip
import html
import json
import re
from typing import Any
from urllib.parse import urlparse

from tripwright.genui.compiler import CompiledPage
from tripwright.genui.guard import GuardResult, INLINE_FARE_LIKE_RE, normalize_fare_text, verified_ratio
from tripwright.genui.schema import SLUG_RE
from tripwright.site import privacy, theme as themes
from tripwright.site.privacy import PUBLIC_BLOCKS, Policy, scan_text
from tripwright.site.share import ShareBlocked, _validate_extra_href

MAX_RUNTIME_GZIP_BYTES = 12 * 1024

# Pure zero-eval vanilla JS runtime (< 4 KB gzipped) with cent-for-cent Python parity.
ISLAND_RUNTIME_JS = r"""(function(){
"use strict";
var MAX_DEPTH=24,MAX_SAFE=Number.MAX_SAFE_INTEGER;
function chk(v){
  if(typeof v==="boolean")return v?1:0;
  if(typeof v!=="number"||!Number.isInteger(v))throw new Error("Expected integer");
  if(Math.abs(v)>MAX_SAFE)throw new Error("Integer overflow");
  return v;
}
function rdiv(a,b){
  if(b===0)return 0;
  var neg=(a<0)!==(b<0),qa=Math.abs(a),qb=Math.abs(b);
  var q=Math.floor(qa/qb),r=qa%qb;
  var res=(r*2>=qb)?q+1:q;
  return chk(neg?-res:res);
}
function cdiv(a,b){
  if(b===0)return 0;
  var qa=Math.abs(a),qb=Math.abs(b);
  if((a>=0)===(b>0))return chk(Math.floor((qa+qb-1)/qb));
  return chk(-Math.floor(qa/qb));
}
function evalAst(node,env,formulas,depth,seen){
  depth=depth||1;seen=seen||{};
  if(depth>MAX_DEPTH)throw new Error("Max AST depth exceeded");
  if(!node||typeof node!=="object")throw new Error("Invalid AST node");
  if("$const" in node)return chk(node.$const);
  var leaves=["$var","$fare","$control","$assumption"];
  for(var i=0;i<leaves.length;i++){
    var k=leaves[i];
    if(k in node){
      var nm=node[k];
      if(!(nm in env))throw new Error("Missing variable: "+nm);
      return chk(env[nm]);
    }
  }
  if("$formula" in node){
    var fn=node.$formula;
    if(fn in env)return chk(env[fn]);
    if(!formulas||!(fn in formulas))throw new Error("Unknown formula: "+fn);
    if(seen[fn])throw new Error("Formula cycle: "+fn);
    var nextSeen=Object.assign({},seen);nextSeen[fn]=1;
    return evalAst(formulas[fn],env,formulas,depth+1,nextSeen);
  }
  var op=node.op,args=node.args;
  if(!Array.isArray(args)||!args.length)throw new Error("Missing args for "+op);
  function ev(c){return evalAst(c,env,formulas,depth+1,seen);}
  if(op==="if")return ev(args[0])!==0?ev(args[1]):ev(args[2]);
  if(op==="and"){for(var a=0;a<args.length;a++){if(ev(args[a])===0)return 0;}return 1;}
  if(op==="or"){for(var o=0;o<args.length;o++){if(ev(args[o])!==0)return 1;}return 0;}
  var vals=args.map(ev);
  if(op==="add"){var s=0;for(var j=0;j<vals.length;j++)s=chk(s+vals[j]);return s;}
  if(op==="sub")return chk(vals[0]-vals[1]);
  if(op==="mul"){var m=1;for(var p=0;p<vals.length;p++)m=chk(m*vals[p]);return m;}
  if(op==="roundDiv")return rdiv(vals[0],vals[1]);
  if(op==="ceilDiv")return cdiv(vals[0],vals[1]);
  if(op==="min")return Math.min.apply(null,vals);
  if(op==="max")return Math.max.apply(null,vals);
  if(op==="eq")return vals[0]===vals[1]?1:0;
  if(op==="gte")return vals[0]>=vals[1]?1:0;
  throw new Error("Unsupported op: "+op);
}
function fmtCents(cents,cur){
  cur=(cur||"EUR").toUpperCase();
  var sign=cents<0?"-":"",abs=Math.abs(cents);
  var w=Math.floor(abs/100),f=String(abs%100).padStart(2,"0");
  var sym=cur==="EUR"?"€":cur==="USD"?"$":cur==="GBP"?"£":cur==="CNY"?"¥":cur==="CHF"?"CHF ":cur+" ";
  return sign+sym+w.toLocaleString("en-US")+"."+f;
}
if(typeof module!=="undefined"&&module.exports){
  module.exports={evalAst:evalAst,fmtCents:fmtCents,MAX_DEPTH:MAX_DEPTH,MAX_SAFE:MAX_SAFE};
}
if(typeof document==="undefined")return;

var root=document.documentElement;
function setLang(lang,save){
  if(lang!=="zh"&&lang!=="en")return;
  root.dataset.language=lang;
  root.lang=lang==="zh"?"zh-CN":"en";
  if(root.dataset["title"+(lang==="zh"?"Zh":"En")])document.title=root.dataset["title"+(lang==="zh"?"Zh":"En")];
  // The hosted site reads the cookie; a page opened from a file has only local storage.
  if(save){try{localStorage.setItem("tw-lang",lang);document.cookie="tw_lang="+lang+";path=/;max-age=31536000;samesite=lax";}catch(e){}}
  document.querySelectorAll("[data-lang-button]").forEach(function(b){
    b.setAttribute("aria-pressed",String(b.dataset.langButton===lang));
  });
}
var qLang=new URLSearchParams(location.search).get("lang");
var sLang=null;try{sLang=(document.cookie.match(/(?:^|; )tw_lang=(zh|en)/)||[])[1]||localStorage.getItem("tw-lang");}catch(e){}
setLang(qLang||sLang||root.dataset.language||"zh",Boolean(qLang));
document.querySelectorAll("[data-lang-button]").forEach(function(b){
  b.addEventListener("click",function(){setLang(b.dataset.langButton,true);});
});

// Close topic drawer on outside click or link click.
document.addEventListener("click",function(ev){
  document.querySelectorAll("details.tw-nav-drawer[open]").forEach(function(d){
    if(!d.contains(ev.target))d.removeAttribute("open");
  });
});

// Single-file preview bundle view switcher (for multi-page preview HTML).
var views=document.querySelectorAll("[data-page-view]");
if(views.length>1){
  var activate=function(slug){
    views.forEach(function(v){v.hidden=v.dataset.pageView!==slug;});
    document.querySelectorAll("[data-page-tab]").forEach(function(a){
      if(a.dataset.pageTab===slug)a.setAttribute("aria-current","page");
      else a.removeAttribute("aria-current");
    });
    document.querySelectorAll("details.tw-nav-drawer[open]").forEach(function(d){d.removeAttribute("open");});
    try{history.replaceState(null,"","#"+slug);}catch(e){}
  };
  document.querySelectorAll("[data-page-tab]").forEach(function(a){
    a.addEventListener("click",function(ev){ev.preventDefault();activate(a.dataset.pageTab);});
  });
  var initHash=(location.hash||"").replace(/^#/,"");
  if(initHash&&document.querySelector('[data-page-view="'+initHash+'"]'))activate(initHash);
}

// Mount every interactive island container.
document.querySelectorAll("[data-tw-island]").forEach(function(host){
  var specEl=host.querySelector('script[type="application/json"].tw-spec-json');
  if(!specEl)return;
  var spec;
  try{spec=JSON.parse(specEl.textContent);}catch(e){return;}
  var stateData=spec.state||{};
  var ledger=(stateData._ledger&&stateData._ledger.fares)||{};
  var evMap=(stateData._ledger&&stateData._ledger.evidence)||{};
  var assumptions=stateData.assumptions||{};
  var ctrlMeta=stateData.controls||{defaults:{},specs:[],dayOverrides:[]};
  var defaults=ctrlMeta.defaults||{};
  var formulas=stateData.formulas||{};
  var sKey="tw:island:"+(host.dataset.tripId||"trip")+":"+spec.slug+":"+(host.dataset.specHash||"v1");

  var current=Object.assign({},defaults);
  try{
    var saved=localStorage.getItem(sKey);
    if(saved){
      var parsed=JSON.parse(saved);
      if(parsed&&typeof parsed==="object"){
        Object.keys(defaults).forEach(function(k){
          if(k in parsed)current[k]=parsed[k];
        });
      }
    }
  }catch(e){}

  function persist(){try{localStorage.setItem(sKey,JSON.stringify(current));}catch(e){}}

  function buildEnv(){
    var env={};
    Object.keys(ledger).forEach(function(fid){env[fid]=ledger[fid].amountMinor;});
    Object.keys(assumptions).forEach(function(ak){env[ak]=assumptions[ak].amountMinor;});
    (ctrlMeta.specs||[]).forEach(function(c){
      var val=current[c.key];
      if(c.options&&c.options.length){
        var found=c.options.find(function(o){return String(o.value)===String(val);});
        env[c.key]=found?found.amountMinor:0;
      }else if(typeof val==="boolean"){
        env[c.key]=val?1:0;
      }else{
        env[c.key]=parseInt(val,10)||0;
      }
    });
    (ctrlMeta.dayOverrides||[]).forEach(function(d){
      var sel=current[d.controlKey];
      var opt=(d.options||[]).find(function(o){return o.id===sel;})||d.options[0];
      env[d.controlKey]=opt?opt.amountMinor:0;
    });
    return env;
  }

  function render(){
    var env=buildEnv();
    var results={};
    var formulaErrors={};
    Object.keys(formulas).forEach(function(fn){
      try{results[fn]=evalAst(formulas[fn],env,formulas,1,{});}catch(e){formulaErrors[fn]=1;}
    });

    // Update control inputs and values.
    host.querySelectorAll("[data-ctrl-input]").forEach(function(inp){
      var k=inp.dataset.ctrlInput;
      if(inp.type==="checkbox")inp.checked=Boolean(current[k]);
      else inp.value=String(current[k]);
    });
    host.querySelectorAll("[data-ctrl-display]").forEach(function(el){
      el.textContent=String(current[el.dataset.ctrlDisplay]);
    });
    host.querySelectorAll("[data-ctrl-option]").forEach(function(btn){
      var k=btn.dataset.ctrlKey,v=btn.dataset.ctrlOption;
      btn.setAttribute("aria-pressed",String(String(current[k])===String(v)));
    });

    // R-18 day overrides: 'Modified' badge & per-day reset button.
    var anyModified=Object.keys(defaults).some(function(k){return String(current[k])!==String(defaults[k]);});
    (ctrlMeta.dayOverrides||[]).forEach(function(d){
      var row=host.querySelector('[data-day-row="'+d.controlKey+'"]');
      if(!row)return;
      var mod=String(current[d.controlKey])!==String(d.defaultOption);
      row.classList.toggle("is-modified",mod);
      var badge=row.querySelector("[data-modified-badge]");
      if(badge)badge.hidden=!mod;
      var rbtn=row.querySelector("[data-reset-control]");
      if(rbtn)rbtn.hidden=!mod;
      row.querySelectorAll("[data-day-opt]").forEach(function(b){
        b.setAttribute("aria-pressed",String(b.dataset.dayOpt===String(current[d.controlKey])));
      });
    });

    // Global reset button state.
    host.querySelectorAll("[data-reset-all]").forEach(function(btn){
      btn.disabled=!anyModified;
      btn.classList.toggle("is-active",anyModified);
    });
    host.querySelectorAll("[data-modified-summary]").forEach(function(el){
      el.hidden=!anyModified;
    });

    // Update scenario & formula outputs.
    host.querySelectorAll("[data-formula-out]").forEach(function(el){
      var fn=el.dataset.formulaOut,cur=el.dataset.currency||"EUR";
      if(formulaErrors[fn])el.textContent="—";
      else if(fn in results)el.textContent=fmtCents(results[fn],cur);
    });

    // Update winner callout dynamically.
    host.querySelectorAll("[data-winner-box]").forEach(function(box){
      var mode=box.dataset.winnerMode||"lowest",cur=box.dataset.currency||"EUR";
      if(mode==="none")return;
      var cards=Array.from(host.querySelectorAll("[data-scenario-card]"));
      if(cards.length<2)return;
      var scored=cards.map(function(c){
        var fn=c.dataset.scenarioFormula;
        return {el:c,id:c.dataset.scenarioCard,zh:c.dataset.labelZh,en:c.dataset.labelEn,val:results[fn]||0};
      });
      scored.sort(function(a,b){return mode==="highest"?b.val-a.val:a.val-b.val;});
      var best=scored[0],second=scored[1],diff=Math.abs(second.val-best.val);
      cards.forEach(function(c){c.classList.toggle("is-winner",c===best.el);});
      var nameZh=box.querySelector("[data-winner-zh]"),nameEn=box.querySelector("[data-winner-en]");
      var diffEl=box.querySelector("[data-winner-diff]");
      if(nameZh)nameZh.textContent=best.zh+"（"+fmtCents(best.val,cur)+"）";
      if(nameEn)nameEn.textContent=best.en+" ("+fmtCents(best.val,cur)+")";
      if(diffEl)diffEl.textContent=fmtCents(diff,cur);
    });
  }

  // Wire control interactions.
  host.querySelectorAll("[data-ctrl-step]").forEach(function(btn){
    btn.addEventListener("click",function(){
      var k=btn.dataset.ctrlKey,delta=parseInt(btn.dataset.ctrlStep,10)||0;
      var c=(ctrlMeta.specs||[]).find(function(x){return x.key===k;});
      var next=(parseInt(current[k],10)||0)+delta;
      if(c&&c.min!==null&&c.min!==undefined)next=Math.max(c.min,next);
      if(c&&c.max!==null&&c.max!==undefined)next=Math.min(c.max,next);
      current[k]=next;persist();render();
    });
  });
  host.querySelectorAll("[data-ctrl-input]").forEach(function(inp){
    inp.addEventListener("input",function(){
      var k=inp.dataset.ctrlInput;
      current[k]=inp.type==="checkbox"?inp.checked:(parseInt(inp.value,10)||0);
      persist();render();
    });
  });
  host.querySelectorAll("[data-ctrl-option]").forEach(function(btn){
    btn.addEventListener("click",function(){
      current[btn.dataset.ctrlKey]=btn.dataset.ctrlOption;
      persist();render();
    });
  });
  host.querySelectorAll("[data-day-opt]").forEach(function(btn){
    btn.addEventListener("click",function(){
      current[btn.dataset.dayKey]=btn.dataset.dayOpt;
      persist();render();
    });
  });
  host.querySelectorAll("[data-reset-control]").forEach(function(btn){
    btn.addEventListener("click",function(){
      var k=btn.dataset.resetControl;
      if(k in defaults){current[k]=defaults[k];persist();render();}
    });
  });
  host.querySelectorAll("[data-reset-all]").forEach(function(btn){
    btn.addEventListener("click",function(){
      current=Object.assign({},defaults);
      try{localStorage.removeItem(sKey);}catch(e){}
      render();
    });
  });

  // Evidence detail drawer.
  var modal=host.querySelector("[data-evidence-drawer]");
  if(modal){
    host.querySelectorAll("[data-open-evidence]").forEach(function(btn){
      btn.addEventListener("click",function(){
        var eid=btn.dataset.openEvidence,ev=evMap[eid];
        if(!ev)return;
        modal.querySelector("[data-ev-title]").textContent=ev.claim||eid;
        modal.querySelector("[data-ev-quote]").textContent=ev.quote||"—";
        modal.querySelector("[data-ev-meta]").textContent=(ev.source||"")+(ev.fetchedAt?" · "+ev.fetchedAt:"")+(ev.stale?" · STALE":"");
        var link=modal.querySelector("[data-ev-link]");
        if(ev.url){link.href=ev.url;link.hidden=false;}else{link.hidden=true;}
        modal.hidden=false;
      });
    });
    var closeBtn=modal.querySelector("[data-ev-close]");
    if(closeBtn)closeBtn.addEventListener("click",function(){modal.hidden=true;});
  }

  // Evidence graph view mode switch (swimlane <-> outline tree).
  host.querySelectorAll("[data-graph-view-btn]").forEach(function(btn){
    btn.addEventListener("click",function(){
      var mode=btn.dataset.graphViewBtn;
      host.querySelectorAll("[data-graph-view-btn]").forEach(function(b){
        b.setAttribute("aria-pressed",String(b===btn));
      });
      host.querySelectorAll("[data-graph-pane]").forEach(function(pane){
        pane.hidden=(pane.dataset.graphPane!==mode);
      });
    });
  });

  // Evidence graph filter & node focus.
  host.querySelectorAll("[data-graph-filter]").forEach(function(chip){
    chip.addEventListener("click",function(){
      var target=chip.dataset.graphFilter;
      host.querySelectorAll("[data-graph-filter]").forEach(function(c){
        c.setAttribute("aria-pressed",String(c===chip));
      });
      host.querySelectorAll("[data-graph-col]").forEach(function(col){
        col.hidden=(target!=="all"&&col.dataset.graphCol!==target);
      });
      host.querySelectorAll("[data-outline-kind]").forEach(function(br){
        var k=br.dataset.outlineKind;
        br.hidden=(target!=="all"&&k!==target&&!(target==="evidence"&&k==="requirement"));
      });
      host.querySelectorAll("[data-svg-node]").forEach(function(sn){
        var kind=sn.dataset.svgKind;
        sn.style.opacity=(target==="all"||kind===target||kind==="plan_item")?"1":"0.22";
      });
    });
  });
  host.querySelectorAll("[data-graph-node]").forEach(function(card){
    card.addEventListener("click",function(){
      var nid=card.dataset.graphNode;
      var active=card.classList.contains("is-focused");
      host.querySelectorAll("[data-graph-node]").forEach(function(c){c.classList.remove("is-focused","is-linked");});
      if(active)return;
      card.classList.add("is-focused");
      var linked=(card.dataset.linkedIds||"").split(",").filter(Boolean);
      linked.forEach(function(lid){
        var other=host.querySelector('[data-graph-node="'+lid+'"]');
        if(other)other.classList.add("is-linked");
      });
    });
  });

  render();
});
})();
"""

# Atlas-consistent editorial stylesheet (strictly lowercase hex colors to avoid false flight-number scan hits).
ISLAND_EXTRA_CSS = """
.tw-shell{max-width:1200px;margin:0 auto;padding-left:var(--step-5);padding-right:var(--step-5)}
.tw-nav{display:flex;align-items:center;gap:0;flex-wrap:wrap;max-width:1200px;margin:0 auto;padding:0 var(--step-5);border-top:1px solid var(--line)}
.tw-nav a,.tw-nav-drawer>summary{display:inline-flex;align-items:center;gap:6px;min-height:44px;padding:0 var(--step-3);color:var(--ink);text-decoration:none;font-size:var(--body-size);border-top:2px solid transparent;cursor:pointer;list-style:none}
.tw-nav a:hover,.tw-nav-drawer>summary:hover{text-decoration:underline}
.tw-nav a[aria-current="page"]{font-weight:700;border-top-color:var(--pin);color:var(--pin)}
.tw-nav-sep{width:1px;height:18px;background:var(--line);margin:0 var(--step-2)}
.tw-nav-drawer{position:relative}
.tw-nav-drawer>summary::-webkit-details-marker{display:none}
.tw-drawer-menu{position:absolute;left:0;top:100%;z-index:20;min-width:220px;background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-2) 0}
.tw-drawer-menu a{display:flex;width:100%;border-top:0;padding:var(--step-2) var(--step-4)}
.tw-drawer-menu a:hover{background:var(--water)}
.tw-hero{padding:var(--step-5) 0 var(--step-4);border-bottom:1px solid var(--line);margin-bottom:var(--step-5)}
.tw-hero h1{font-size:var(--heading-1-size);margin:var(--step-1) 0 var(--step-2)}
.tw-hero .tw-lede{color:var(--ink-2);max-width:72ch;margin:0}
.tw-section{margin:0 0 var(--step-6)}
.tw-section-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:var(--step-2);margin-bottom:var(--step-3);padding-bottom:var(--step-2);border-bottom:1px solid var(--ink)}
.tw-section-head h2{font-size:var(--heading-2-size);margin:0}
.tw-banner{background:var(--water);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3) var(--step-4);margin-bottom:var(--step-4);display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--step-3)}
.tw-banner.warn{background:#fdf3d7;border-color:#d4a72c}
.tw-num{font-family:var(--figure-font);font-variant-numeric:tabular-nums}
.tw-btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;min-height:44px;padding:0 var(--step-3);border:1px solid var(--ink);border-radius:var(--r-panel);background:var(--paper);color:var(--ink);font:inherit;font-size:var(--body-size);font-weight:600;cursor:pointer}
.tw-btn:disabled{opacity:.42;cursor:not-allowed}
.tw-btn.is-active,.tw-btn[aria-pressed="true"]{background:var(--ink);color:var(--paper)}
.tw-btn.subtle{border-color:var(--line);font-weight:500;min-height:36px;padding:0 var(--step-2);font-size:var(--label-size)}
.tw-btn.subtle[aria-pressed="true"]{background:var(--pin);border-color:var(--pin);color:var(--paper)}
.tw-badge{display:inline-flex;align-items:center;gap:4px;padding:2px 8px;border-radius:var(--r-panel);font-size:var(--label-size);font-weight:600;border:1px solid var(--line);background:var(--paper);color:var(--ink)}
.tw-badge.verified{border-color:#1e6f43;color:#1e6f43;background:#ecf7f0}
.tw-badge.stale{border-color:#9a6700;color:#7a4f00;background:#fdf3d7}
.tw-badge.assumption{border-style:dashed;border-color:#b45309;color:#9a3412;background:#fff7ed}
.tw-badge.gap{border-color:#a33a2c;color:#a33a2c;background:#fdecec}
.tw-badge.modified{border-color:var(--pin);color:var(--paper);background:var(--pin)}
.tw-badge.rec{border-color:var(--pin);color:var(--pin);background:var(--water)}
.tw-controls{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,220px),1fr));gap:var(--step-3);margin-bottom:var(--step-4)}
.tw-ctrl{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3)}
.tw-ctrl-lbl{display:flex;justify-content:space-between;align-items:baseline;font-weight:600;margin-bottom:var(--step-2);font-size:var(--body-size)}
.tw-stepper{display:flex;align-items:center;gap:var(--step-2)}
.tw-stepper input[type="range"]{flex:1;min-width:0}
.tw-days-box{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3) var(--step-4);margin-bottom:var(--step-4)}
.tw-days-head{display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:var(--step-2);margin-bottom:var(--step-3)}
.tw-day-row{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:var(--step-2);padding:var(--step-2) var(--step-2);border-top:1px solid var(--line)}
.tw-day-row.is-modified{background:var(--water)}
.tw-day-meta{display:flex;align-items:center;gap:var(--step-2);min-width:0;flex:1 1 180px}
.tw-day-opts{display:flex;flex-wrap:wrap;align-items:center;gap:var(--step-1)}
.tw-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:var(--step-4)}
.tw-card{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-4);display:flex;flex-direction:column;gap:var(--step-2)}
.tw-card.is-winner,.tw-card.is-rec{border-color:var(--pin);border-width:2px}
.tw-card-head{display:flex;justify-content:space-between;align-items:flex-start;gap:var(--step-2)}
.tw-card-head h3{font-size:var(--heading-3-size);margin:0}
.tw-total{font-size:26px;font-weight:700;color:var(--ink);margin:var(--step-1) 0}
.tw-breakdown{list-style:none;margin:var(--step-2) 0 0;padding:var(--step-2) 0 0;border-top:1px solid var(--line);display:grid;gap:var(--step-1);font-size:var(--body-size)}
.tw-breakdown li{display:flex;justify-content:space-between;align-items:baseline;gap:var(--step-2);flex-wrap:wrap}
.tw-kv{display:grid;grid-template-columns:auto minmax(0,1fr);gap:var(--step-1) var(--step-3);font-size:var(--body-size);margin:0}
.tw-kv dt{color:var(--ink-2);font-weight:600}
.tw-kv dd{margin:0}
.tw-hl{margin:var(--step-1) 0 0;padding-left:18px;font-size:var(--body-size);color:var(--ink)}
.tw-table-wrap{max-width:100%;overflow-x:auto;background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel)}
.tw-table{width:100%;border-collapse:collapse;font-size:var(--body-size)}
.tw-table th,.tw-table td{overflow-wrap:break-word;text-align:left;padding:var(--step-2) var(--step-3);border-bottom:1px solid var(--line);vertical-align:top}
.tw-table thead th{background:var(--water);font-weight:700;white-space:nowrap}
.tw-table tr.is-rec td{background:#eef4fb}
.tw-ev-btn{background:none;border:0;padding:0;color:var(--pin);text-decoration:underline;cursor:pointer;font:inherit;font-size:var(--label-size)}
.tw-drawer-panel{position:fixed;right:var(--step-4);bottom:var(--step-4);z-index:30;max-width:min(420px,calc(100vw - 32px));background:var(--paper);border:2px solid var(--ink);border-radius:var(--r-panel);padding:var(--step-4)}
.tw-graph-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,150px),1fr));gap:var(--step-3);margin-bottom:var(--step-4)}
.tw-kpi{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3)}
.tw-kpi strong{display:block;font-size:22px;line-height:1.2}
.tw-kpi span{font-size:var(--label-size);color:var(--ink-2)}
.tw-graph-svg-wrap{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3);margin-bottom:var(--step-4);overflow:hidden}
.tw-graph-svg-wrap svg{display:block;width:100%;height:auto}
.tw-graph-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:var(--step-4)}
.tw-graph-node{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3);margin-bottom:var(--step-2);cursor:pointer}
.tw-graph-node.is-focused{border-color:var(--pin);border-width:2px;background:var(--water)}
.tw-graph-node.is-linked{border-color:var(--ink);border-width:2px}
.tw-graph-outline{display:grid;gap:var(--step-3)}
.tw-outline-branch{background:var(--paper);border:1px solid var(--line);border-radius:var(--r-panel);padding:var(--step-3)}
.tw-outline-branch>summary{display:flex;justify-content:space-between;align-items:center;gap:var(--step-2);cursor:pointer;font-weight:700;list-style:none}
.tw-outline-branch>summary::-webkit-details-marker{display:none}
.tw-outline-list{list-style:none;margin:var(--step-2) 0 0;padding:var(--step-2) 0 0 var(--step-4);border-top:1px solid var(--line);border-left:2px solid var(--line);display:grid;gap:var(--step-2)}
.tw-outline-item{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:var(--step-2);font-size:var(--body-size)}
.tw-note{background:var(--paper);border:1px solid var(--line);border-left:3px solid var(--ink);border-radius:var(--r-panel);padding:var(--step-3) var(--step-4)}
.tw-note.positive{border-left-color:#1e6f43;background:#ecf7f0}
.tw-note.warning{border-left-color:#b45309;background:#fff7ed}
.tw-filters{display:flex;flex-wrap:wrap;gap:var(--step-2);margin-bottom:var(--step-3)}
@media(max-width:760px){
  .tw-shell,.tw-nav{padding-left:var(--step-4);padding-right:var(--step-4)}
  .tw-hero h1{font-size:var(--heading-2-size)}
  .tw-drawer-menu{position:static;border-left:0;border-right:0;min-width:100%}
  .tw-nav-drawer{width:100%}
}
"""


def island_runtime_gzip_bytes() -> int:
    """Return exact gzipped byte length of the embedded zero-eval JS runtime."""
    return len(gzip.compress(ISLAND_RUNTIME_JS.encode("utf-8"), compresslevel=9))


def _esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=True)


_INLINE_FARE_TOKEN_RE = re.compile(r":fare\[([a-zA-Z0-9_.-]+)\]")


def _render_text_with_fares(text: str, fares_map: dict[str, Any] | None = None, *, plain: bool = False) -> str:
    """Escape text and deterministically expand verified :fare[id] inline tokens into formatted ledger prices (G8)."""
    if not fares_map or ":fare[" not in text:
        return _esc(text)
    out: list[str] = []
    pos = 0
    for m in _INLINE_FARE_TOKEN_RE.finditer(text):
        out.append(_esc(text[pos:m.start()]))
        fid = m.group(1)
        fare = fares_map.get(fid)
        if isinstance(fare, dict) and fare.get("amountMinor") is not None:
            amt = _fmt_cents(int(fare["amountMinor"]), str(fare.get("currency") or "EUR"))
            if plain:
                out.append(_esc(amt))
            else:
                ev_id = fare.get("evidenceId")
                stale = bool(fare.get("stale"))
                if ev_id:
                    ev_btn = _render_evidence_button(ev_id, stale)
                elif stale:
                    ev_btn = f' <span class="tw-badge stale">{_lbl("待复核", "Stale")}</span>'
                else:
                    ev_btn = f' <span class="tw-badge stale">{_lbl("未附出处", "Unverified")}</span>'
                out.append(f'<span class="tw-num" data-inline-fare="{_esc(fid)}">{_esc(amt)}</span>{ev_btn}')
        else:
            out.append(_esc(m.group(0)))
        pos = m.end()
    out.append(_esc(text[pos:]))
    return "".join(out)


def _plain_text_with_fares(text: str, fares_map: dict[str, Any] | None = None) -> str:
    if not fares_map or ":fare[" not in text:
        return text
    def _rep(m: re.Match[str]) -> str:
        fare = fares_map.get(m.group(1))
        if isinstance(fare, dict) and fare.get("amountMinor") is not None:
            return _fmt_cents(int(fare["amountMinor"]), str(fare.get("currency") or "EUR"))
        return m.group(0)
    return _INLINE_FARE_TOKEN_RE.sub(_rep, text)


def _bi(val: dict[str, str] | str | None, fallback: str = "", fares_map: dict[str, Any] | None = None) -> str:
    if val is None:
        zh = en = fallback
    elif isinstance(val, dict):
        zh = str(val.get("zh") or val.get("en") or fallback)
        en = str(val.get("en") or val.get("zh") or fallback)
    else:
        zh = en = str(val)
    return f'<span class="zh" lang="zh-CN">{_render_text_with_fares(zh, fares_map)}</span><span class="en">{_render_text_with_fares(en, fares_map)}</span>'


def _lbl(zh: str, en: str) -> str:
    return f'<span class="zh" lang="zh-CN">{_esc(zh)}</span><span class="en">{_esc(en)}</span>'


def _fmt_cents(cents: int, currency: str = "EUR") -> str:
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(int(cents)), 100)
    sym = {"EUR": "€", "USD": "$", "GBP": "£", "CHF": "CHF ", "CNY": "¥"}.get(currency.upper(), f"{currency} ")
    return f"{sign}{sym}{whole:,}.{frac:02d}"


def _safe_json_script(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def _safe_href(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val:
        return None
    if not val.lower().startswith(("http://", "https://")):
        return _validate_extra_href(val, None)[0]
    parsed = urlparse(val)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return val
    return None


def build_site_manifest(
    compiled_pages: list[CompiledPage],
    *,
    trip_meta: dict[str, Any] | None = None,
    extra_links: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build deterministic SiteManifest with nav layout rules (fixed modules first; topics <=2 inline, >=3 drawer)."""
    meta = trip_meta or {}
    pinned_modules: list[dict[str, Any]] = []
    pinned_topics: list[dict[str, Any]] = []
    unpinned: list[dict[str, Any]] = []

    for page in compiled_pages:
        page_fares = ((page.render_ir.get("state") or {}).get("_ledger") or {}).get("fares") or {}
        clean_title = {
            "zh": _plain_text_with_fares(str(page.title.get("zh") or page.slug), page_fares),
            "en": _plain_text_with_fares(str(page.title.get("en") or page.slug), page_fares),
        }
        entry = {
            "slug": page.slug,
            "kind": page.kind,
            "title": clean_title,
            "href": f"{page.slug}.html",
            "pin_nav": page.pin_nav,
            "placement": page.placement,
            "day": page.day,
            "degraded": page.degraded,
            "spec_hash": page.spec_hash,
        }
        if not page.pin_nav:
            unpinned.append(entry)
        elif page.kind in ("module", "graph"):
            pinned_modules.append(entry)
        else:
            pinned_topics.append(entry)

    # Critical threshold: <= 2 pinned topic pages lay out directly in <nav>; >= 3 collapse into drawer.
    topic_drawer = len(pinned_topics) >= 3
    direct_topics = [] if topic_drawer else pinned_topics
    drawer_topics = pinned_topics if topic_drawer else []

    seen_hrefs = {e["href"] for e in pinned_modules + pinned_topics}
    normalized_extras: list[dict[str, Any]] = []
    for item in extra_links or []:
        if not isinstance(item, dict):
            continue
        href = _safe_href(item.get("href") or item.get("url"))
        if not href or href in seen_hrefs:
            continue
        seen_hrefs.add(href)
        raw_title = item.get("title") or item.get("label") or href
        if isinstance(raw_title, dict):
            title = {"zh": str(raw_title.get("zh") or raw_title.get("en") or href), "en": str(raw_title.get("en") or raw_title.get("zh") or href)}
        else:
            title = {"zh": str(raw_title), "en": str(raw_title)}
        normalized_extras.append({"href": href, "title": title, "external": href.startswith(("http://", "https://"))})

    return {
        "schemaVersion": "site-manifest/v1",
        "trip_id": str(meta.get("trip_id") or "trip"),
        "title": meta.get("title") or {"zh": "行程站点", "en": "Trip Site"},
        "modules": pinned_modules,
        **({"share_nav": meta["share_nav"]} if "share_nav" in meta else {}),
        "direct_topics": direct_topics,
        "drawer_topics": drawer_topics,
        "topic_drawer": topic_drawer,
        "extra_links": normalized_extras,
        "unpinned": unpinned,
    }


def _render_nav(manifest: dict[str, Any], *, current_slug: str | None = None, bundle_mode: bool = False) -> str:
    parts: list[str] = ['<nav class="tw-nav" aria-label="Site navigation">']
    if not bundle_mode:
        if nav := manifest.get("share_nav"):
            parts.append(f'<a href="index.html">{_lbl("首页", "Home")}</a>')
            parts.append(f'<a href="index.html#days">{_lbl("每日", "Day by day")}</a>')
            if nav["log"]:
                parts.append(f'<a href="log.html">{_lbl("实录", "Trip log")}</a>')
            if nav["pending"]:
                parts.append(f'<a href="index.html#pending">{_lbl("待确认", "Pending")}</a>')
        else:
            parts.append(f'<a href="index.html">{_lbl("总览", "Overview")}</a>')

    def page_link(entry: dict[str, Any]) -> str:
        slug = entry["slug"]
        href = f"#{slug}" if bundle_mode else entry["href"]
        tab_attr = f' data-page-tab="{_esc(slug)}"' if bundle_mode else ""
        cur_attr = ' aria-current="page"' if slug == current_slug else ""
        return f'<a href="{_esc(href)}"{tab_attr}{cur_attr}>{_bi(entry["title"])}</a>'

    for mod in manifest["modules"]:
        parts.append(page_link(mod))

    if manifest["modules"] and (manifest["direct_topics"] or manifest["drawer_topics"]):
        parts.append('<span class="tw-nav-sep" aria-hidden="true"></span>')

    for topic in manifest["direct_topics"]:
        parts.append(page_link(topic))

    if manifest["topic_drawer"] and manifest["drawer_topics"]:
        count = len(manifest["drawer_topics"])
        items_html = "".join(page_link(t) for t in manifest["drawer_topics"])
        parts.append(
            f'<details class="tw-nav-drawer" data-topic-drawer>'
            f'<summary>{_lbl(f"更多专题 ({count})", f"More topics ({count})")} ▾</summary>'
            f'<div class="tw-drawer-menu">{items_html}</div>'
            f"</details>"
        )

    for ext in manifest["extra_links"]:
        attrs = ' target="_blank" rel="noopener noreferrer"' if ext["external"] else ""
        parts.append(f'<a href="{_esc(ext["href"])}"{attrs}>{_bi(ext["title"])}</a>')

    parts.append("</nav>")
    return "".join(parts)


def _render_evidence_button(evidence_id: str | None, stale: bool = False) -> str:
    if not evidence_id:
        return ""
    badge_cls = "stale" if stale else "verified"
    badge_txt = _lbl("待复核", "Stale") if stale else _lbl("已核", "Verified")
    return (
        f' <span class="tw-badge {badge_cls}">{badge_txt}</span>'
        f' <button type="button" class="tw-ev-btn" data-open-evidence="{_esc(evidence_id)}">{_lbl("出处", "Source")}</button>'
    )


def _render_price_chip(info: dict[str, Any] | None) -> str:
    if not info:
        return "—"
    amt = _fmt_cents(int(info.get("amountMinor", 0)), str(info.get("currency") or "EUR"))
    if info.get("assumption"):
        return f'<span class="tw-num">{_esc(amt)}</span> <span class="tw-badge assumption">{_lbl("未核估算", "Unverified estimate")}</span>'
    ev_html = _render_evidence_button(info.get("evidenceId"), bool(info.get("stale")))
    if not ev_html and info.get("stale"):
        ev_html = f' <span class="tw-badge stale">{_lbl("待复核", "Stale")}</span>'
    elif not ev_html:
        # G9: Never label a price 'Verified' when no evidence_id is attached.
        ev_html = f' <span class="tw-badge stale">{_lbl("未附出处", "Unverified")}</span>'
    return f'<span class="tw-num">{_esc(amt)}</span>{ev_html}'


def _render_controls(controls_state: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    specs = controls_state.get("specs") or []
    if not specs:
        return ""
    cards: list[str] = []
    for ctrl in specs:
        key = ctrl["key"]
        ctype = ctrl.get("type", "number")
        val = ctrl.get("default")
        unit = f' <span class="muted">{_render_text_with_fares(str(ctrl["unit"]), fares_map)}</span>' if ctrl.get("unit") else ""
        if ctype in ("number", "slider"):
            min_v = ctrl.get("min") if ctrl.get("min") is not None else 0
            max_v = ctrl.get("max") if ctrl.get("max") is not None else 20
            step = ctrl.get("step") or 1
            aria_lbl = _plain_text_with_fares(str(ctrl["label"]["en"]), fares_map)
            body = (
                f'<div class="tw-stepper">'
                f'<button type="button" class="tw-btn subtle" data-ctrl-key="{_esc(key)}" data-ctrl-step="-{step}" aria-label="Decrease">−</button>'
                f'<input type="range" min="{min_v}" max="{max_v}" step="{step}" value="{_esc(val)}" data-ctrl-input="{_esc(key)}" aria-label="{_esc(aria_lbl)}">'
                f'<button type="button" class="tw-btn subtle" data-ctrl-key="{_esc(key)}" data-ctrl-step="{step}" aria-label="Increase">+</button>'
                f"</div>"
            )
            disp = f'<span class="tw-num"><span data-ctrl-display="{_esc(key)}">{_esc(val)}</span>{unit}</span>'
        elif ctype == "toggle":
            checked = " checked" if val else ""
            body = (
                f'<label style="display:flex;align-items:center;gap:8px;min-height:44px;cursor:pointer">'
                f'<input type="checkbox" data-ctrl-input="{_esc(key)}"{checked}>'
                f'{_lbl("开启", "Enabled")}</label>'
            )
            disp = ""
        else:
            asm_badge = f' <span class="tw-badge assumption">{_lbl("未核估算", "Unverified estimate")}</span>'
            opts = "".join(
                f'<button type="button" class="tw-btn subtle" data-ctrl-key="{_esc(key)}" '
                f'data-ctrl-option="{_esc(opt["value"])}" aria-pressed="{ "true" if str(opt["value"]) == str(val) else "false" }">'
                f'{_bi(opt["label"], fares_map=fares_map)}'
                f'{asm_badge if opt.get("assumption") else ""}'
                f'</button>'
                for opt in ctrl.get("options") or []
            )
            body = f'<div class="tw-day-opts">{opts}</div>'
            disp = ""
        cards.append(f'<div class="tw-ctrl"><div class="tw-ctrl-lbl"><span>{_bi(ctrl["label"], fares_map=fares_map)}</span>{disp}</div>{body}</div>')
    return f'<div class="tw-controls">{"".join(cards)}</div>'


def _render_budget_calc(props: dict[str, Any], controls_state: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    currency = str(props.get("currency") or "EUR")
    scenarios = props.get("scenarios") or []
    daily_defaults = props.get("dailyDefaults") or []
    winner_mode = str(props.get("winnerMode") or "lowest")

    reset_bar = ""
    if props.get("showResetControls", True):
        reset_bar = (
            f'<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
            f'<span class="tw-badge modified" data-modified-summary hidden>{_lbl("你改过", "Changed by you")}</span>'
            f'<button type="button" class="tw-btn subtle" data-reset-all disabled>{_lbl("恢复默认", "Reset defaults")}</button>'
            f"</div>"
        )

    winner_html = ""
    if len(scenarios) >= 2 and winner_mode != "none":
        ordered = sorted(scenarios, key=lambda s: int(s.get("defaultTotalMinor", 0)), reverse=(winner_mode == "highest"))
        best, second = ordered[0], ordered[1]
        diff = abs(int(second.get("defaultTotalMinor", 0)) - int(best.get("defaultTotalMinor", 0)))
        best_zh = _plain_text_with_fares(str(best["label"]["zh"]), fares_map)
        best_en = _plain_text_with_fares(str(best["label"]["en"]), fares_map)
        winner_html = (
            f'<div class="tw-banner" data-winner-box data-winner-mode="{_esc(winner_mode)}" data-currency="{_esc(currency)}">'
            f'<div><strong>{_lbl("当前较优方案", "Current best option")}: </strong>'
            f'<span class="zh" lang="zh-CN" data-winner-zh>{_esc(best_zh)}（{_esc(_fmt_cents(best["defaultTotalMinor"], currency))}）</span>'
            f'<span class="en" data-winner-en>{_esc(best_en)} ({_esc(_fmt_cents(best["defaultTotalMinor"], currency))})</span></div>'
            f'<div class="tw-num">{_lbl("差价节省", "Savings delta")}: <strong data-winner-diff>{_esc(_fmt_cents(diff, currency))}</strong></div>'
            f"</div>"
        )

    day_html = ""
    if daily_defaults:
        rows: list[str] = []
        for day_item in daily_defaults:
            ckey = day_item["controlKey"]
            def_opt = day_item["defaultOption"]
            btns: list[str] = []
            for opt in day_item.get("options") or []:
                price_txt = _fmt_cents(int(opt.get("amountMinor", 0)), str(opt.get("currency") or currency))
                asm_tag = f' · {_lbl("未核估算", "Unverified est.")}' if opt.get("assumption") else ""
                pressed = "true" if opt["id"] == def_opt else "false"
                btns.append(
                    f'<button type="button" class="tw-btn subtle" data-day-key="{_esc(ckey)}" '
                    f'data-day-opt="{_esc(opt["id"])}" aria-pressed="{pressed}">'
                    f'{_bi(opt["label"], fares_map=fares_map)} <span class="tw-num">({_esc(price_txt)}{asm_tag})</span></button>'
                )
            rows.append(
                f'<div class="tw-day-row" data-day-row="{_esc(ckey)}">'
                f'<div class="tw-day-meta"><span class="tw-num">{_esc(day_item["day"])}</span>'
                f'<strong>{_bi(day_item["label"], fares_map=fares_map)}</strong>'
                f'<span class="tw-badge modified" data-modified-badge hidden>{_lbl("已改", "Modified")}</span></div>'
                f'<div class="tw-day-opts">{"".join(btns)}'
                f'<button type="button" class="tw-btn subtle" data-reset-control="{_esc(ckey)}" hidden>{_lbl("改回默认", "Reset day")}</button>'
                f"</div></div>"
            )
        day_html = (
            f'<div class="tw-days-box"><div class="tw-days-head">'
            f'<strong>{_lbl("每天做什么（改动只存在这台设备上）", "What to do each day (changes stay on this device)")}</strong>'
            f"</div>{''.join(rows)}</div>"
        )

    cards_html: list[str] = []
    for sc in scenarios:
        sc_curr = str(sc.get("currency") or currency)
        cls = "tw-card is-winner" if sc.get("highlight") else "tw-card"
        badge = f'<span class="tw-badge rec">{_bi(sc["badge"], fares_map=fares_map)}</span>' if sc.get("badge") else ""
        lines_html: list[str] = []
        for line in sc.get("breakdown") or []:
            if line.get("formulaRef"):
                amt_html = f'<span class="tw-num" data-formula-out="{_esc(line["formulaRef"])}" data-currency="{_esc(line.get("currency") or sc_curr)}">{_esc(_fmt_cents(line.get("amountMinor", 0), line.get("currency") or sc_curr))}</span>'
            else:
                amt_html = _render_price_chip(line)
            lines_html.append(f'<li><span>{_bi(line["label"], fares_map=fares_map)}</span><span>{amt_html}</span></li>')
        breakdown_ul = f'<ul class="tw-breakdown">{"".join(lines_html)}</ul>' if lines_html else ""
        lbl_zh = _plain_text_with_fares(str(sc["label"]["zh"]), fares_map)
        lbl_en = _plain_text_with_fares(str(sc["label"]["en"]), fares_map)
        cards_html.append(
            f'<article class="{cls}" data-scenario-card="{_esc(sc["id"])}" data-scenario-formula="{_esc(sc["formulaRef"])}" '
            f'data-label-zh="{_esc(lbl_zh)}" data-label-en="{_esc(lbl_en)}">'
            f'<div class="tw-card-head"><h3>{_bi(sc["label"], fares_map=fares_map)}</h3>{badge}</div>'
            f'<div class="tw-total tw-num" data-formula-out="{_esc(sc["formulaRef"])}" data-currency="{_esc(sc_curr)}">'
            f'{_esc(_fmt_cents(sc.get("defaultTotalMinor", 0), sc_curr))}</div>'
            f"{breakdown_ul}</article>"
        )

    return (
        f'<section class="tw-section">'
        f'<div class="tw-section-head"><h2>{_bi(props.get("title"), fares_map=fares_map)}</h2>{reset_bar}</div>'
        f"{winner_html}{_render_controls(controls_state, fares_map=fares_map)}{day_html}"
        f'<div class="tw-grid">{"".join(cards_html)}</div>'
        f"</section>"
    )


def _render_spot_cards(props: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    cards_html: list[str] = []
    for card in props.get("cards") or []:
        cls = "tw-card is-rec" if card.get("recommended") else "tw-card"
        rec_badge = f'<span class="tw-badge rec">{_lbl("推荐首选", "Recommended")}</span>' if card.get("recommended") else ""
        hours_val = _render_text_with_fares(card.get("hoursText") or "—", fares_map) + _render_evidence_button(card.get("hoursEvidenceId"), bool(card.get("hoursStale")))
        transit_row = f'<dt>{_lbl("交通", "Transit")}</dt><dd>{_bi(card["transit"], fares_map=fares_map)}</dd>' if card.get("transit") else ""
        hl_list = (
            f'<ul class="tw-hl">{"".join(f"<li>{_bi(h, fares_map=fares_map)}</li>" for h in card.get("highlights") or [])}</ul>'
            if card.get("highlights") else ""
        )
        reason_box = (
            f'<div class="tw-note positive">{_lbl("推荐理由：", "Why pick: ")}{_bi(card["recommendReason"], fares_map=fares_map)}</div>'
            if card.get("recommendReason") else ""
        )
        site_link = (
            f'<div><a href="{_esc(card["url"])}" target="_blank" rel="noopener noreferrer">{_lbl("官方页面", "Official site")} ↗</a></div>'
            if card.get("url") else ""
        )
        cards_html.append(
            f'<article class="{cls}">'
            f'<div class="tw-card-head"><div><h3>{_render_text_with_fares(str(card["name"]), fares_map)}</h3>'
            f'<div class="muted small">{_render_text_with_fares(str(card["area"]), fares_map)}</div></div>{rec_badge}</div>'
            f'<dl class="tw-kv">'
            f'<dt>{_lbl("单次票", "Day pass")}</dt><dd>{_render_price_chip(card.get("entryPrice"))}</dd>'
            f'<dt>{_lbl("租鞋", "Shoe rental")}</dt><dd>{_render_price_chip(card.get("rentalPrice"))}</dd>'
            f'<dt>{_lbl("营业时间", "Hours")}</dt><dd>{hours_val}</dd>'
            f"{transit_row}</dl>{hl_list}{reason_box}{site_link}</article>"
        )
    return (
        f'<section class="tw-section">'
        f'<div class="tw-section-head"><h2>{_bi(props.get("title"), fares_map=fares_map)}</h2></div>'
        f'<div class="tw-grid">{"".join(cards_html)}</div>'
        f"</section>"
    )


def _render_comparison_table(props: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    cols = props.get("columns") or []
    rows = props.get("rows") or []
    head_cells = f'<th>{_lbl("项目", "Item")}</th>' + "".join(f'<th>{_bi(c["label"], fares_map=fares_map)}</th>' for c in cols)
    body_rows: list[str] = []
    for row in rows:
        rec = ' class="is-rec"' if row.get("recommended") else ""
        rec_tag = f' <span class="tw-badge rec">{_lbl("推荐", "Pick")}</span>' if row.get("recommended") else ""
        tds = [f'<td><strong>{_bi(row["label"], fares_map=fares_map)}</strong>{rec_tag}</td>']
        for col in cols:
            cell = (row.get("cells") or {}).get(col["key"]) or {}
            if "amountMinor" in cell and ("fareId" in cell or cell.get("assumption")):
                tds.append(f"<td>{_render_price_chip(cell)}</td>")
            elif "formulaRef" in cell:
                tds.append(
                    f'<td><span class="tw-num" data-formula-out="{_esc(cell["formulaRef"])}" '
                    f'data-currency="{_esc(cell.get("currency") or "EUR")}">'
                    f'{_esc(_fmt_cents(cell.get("amountMinor", 0), cell.get("currency") or "EUR"))}</span></td>'
                )
            elif "evidenceId" in cell:
                tds.append(f'<td>{_bi(cell.get("text"), fares_map=fares_map)}{_render_evidence_button(cell["evidenceId"], bool(cell.get("stale")))}</td>')
            else:
                tds.append(f'<td>{_bi(cell.get("text"), "—", fares_map=fares_map)}</td>')
        body_rows.append(f"<tr{rec}>{''.join(tds)}</tr>")
    return (
        f'<section class="tw-section">'
        f'<div class="tw-section-head"><h2>{_bi(props.get("title"), fares_map=fares_map)}</h2></div>'
        f'<div class="tw-table-wrap"><table class="tw-table"><thead><tr>{head_cells}</tr></thead>'
        f'<tbody>{"".join(body_rows)}</tbody></table></div></section>'
    )


def _render_decision_matrix(props: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    criteria = props.get("criteria") or []
    options = props.get("options") or []
    head = (
        f'<th>{_lbl("候选方案", "Candidate")}</th>'
        + "".join(f'<th>{_bi(c["label"], fares_map=fares_map)} <span class="muted tw-num">(×{c["weight"]})</span></th>' for c in criteria)
        + f'<th>{_lbl("加权总分", "Weighted")}</th>'
    )
    rows: list[str] = []
    for opt in options:
        cls = ' class="is-rec"' if opt.get("recommended") else ""
        badge = f' <span class="tw-badge rec">{_lbl("推荐", "Pick")}</span>' if opt.get("recommended") else ""
        cells = [f'<td><strong>{_bi(opt["label"], fares_map=fares_map)}</strong>{badge}'
                 + (f'<div class="muted small">{_bi(opt["summary"], fares_map=fares_map)}</div>' if opt.get("summary") else "") + "</td>"]
        for c in criteria:
            cells.append(f'<td class="tw-num">{_esc(opt.get("scores", {}).get(c["key"], 0))}</td>')
        cells.append(f'<td class="tw-num"><strong>{_esc(opt.get("weightedScore", 0))}</strong></td>')
        rows.append(f"<tr{cls}>{''.join(cells)}</tr>")
    return (
        f'<section class="tw-section">'
        f'<div class="tw-section-head"><h2>{_bi(props.get("title"), fares_map=fares_map)}</h2></div>'
        f'<div class="tw-table-wrap"><table class="tw-table"><thead><tr>{head}</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div></section>'
    )


def _render_evidence_graph_svg(graph: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    """Zero-external-dependency SVG relationship diagram: Requirements -> Plan Items -> Evidence & Open Gaps."""
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    cols = {
        "requirement": [n for n in nodes if n["kind"] == "requirement"],
        "plan_item": [n for n in nodes if n["kind"] == "plan_item"],
        "evidence": [n for n in nodes if n["kind"] == "evidence"],
        "pending": [n for n in nodes if n["kind"] == "pending"],
    }
    right_nodes = cols["evidence"] + cols["pending"]
    col_x = {"requirement": 24, "plan_item": 330, "right": 636}
    box_w, box_h, row_gap, top_y = 250, 46, 16, 44
    max_rows = max(len(cols["requirement"]), len(cols["plan_item"]), len(right_nodes), 1)
    height = top_y + max_rows * (box_h + row_gap) + 24
    width = 910

    positions: dict[str, tuple[int, int]] = {}
    for idx, n in enumerate(cols["requirement"]):
        positions[n["id"]] = (col_x["requirement"], top_y + idx * (box_h + row_gap))
    for idx, n in enumerate(cols["plan_item"]):
        positions[n["id"]] = (col_x["plan_item"], top_y + idx * (box_h + row_gap))
    for idx, n in enumerate(right_nodes):
        positions[n["id"]] = (col_x["right"], top_y + idx * (box_h + row_gap))

    svg_parts: list[str] = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Requirements and evidence graph">',
        '<text x="24" y="24" font-size="12" font-weight="700" fill="#55606b">REQUIREMENTS / 需求</text>',
        '<text x="330" y="24" font-size="12" font-weight="700" fill="#55606b">PLAN ITEMS / 行程安排</text>',
        '<text x="636" y="24" font-size="12" font-weight="700" fill="#55606b">EVIDENCE &amp; GAPS / 证据与缺口</text>',
    ]

    for edge in edges:
        src, dst, rel = edge["source"], edge["target"], edge["relation"]
        if src not in positions or dst not in positions:
            continue
        sx, sy = positions[src]
        dx, dy = positions[dst]
        if sx < dx:
            x1, y1, x2, y2 = sx + box_w, sy + box_h // 2, dx, dy + box_h // 2
        else:
            x1, y1, x2, y2 = sx, sy + box_h // 2, dx + box_w, dy + box_h // 2
        mx = (x1 + x2) // 2
        if rel == "satisfies":
            stroke, dash = "#1b2430", ""
        elif rel == "backed_by":
            stroke = "#9a6700" if edge.get("label") in ("stale", "uncounted") else "#2b64cc"
            dash = ' stroke-dasharray="5 3"' if edge.get("label") in ("stale", "uncounted") else ""
        else:
            stroke, dash = "#a33a2c", ' stroke-dasharray="4 4"'
        svg_parts.append(f'<path d="M{x1},{y1} C{mx},{y1} {mx},{y2} {x2},{y2}" fill="none" stroke="{stroke}" stroke-width="1.75"{dash}/>')

    for n in nodes:
        if n["id"] not in positions:
            continue
        x, y = positions[n["id"]]
        kind = n["kind"]
        if kind == "requirement":
            fill, stroke = ("#ecf7f0", "#1e6f43") if n.get("status") == "satisfied" else ("#ffffff", "#1b2430")
        elif kind == "plan_item":
            fill, stroke = ("#dce7ee", "#2b64cc") if n.get("verified") else ("#ffffff", "#55606b")
        elif kind == "evidence":
            fill, stroke = ("#ecf7f0", "#1e6f43") if n.get("verified") else ("#fdf3d7", "#9a6700")
        else:
            fill, stroke = "#fdecec", "#a33a2c"
        short = _plain_text_with_fares(str(n.get("label") or n["id"]), fares_map)
        if len(short) > 28:
            short = short[:27] + "…"
        sub = str(n.get("subtype") or kind)
        svg_parts.append(
            f'<g data-svg-node="{_esc(n["id"])}" data-svg-kind="{_esc(kind)}">'
            f'<rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="4" fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
            f'<text x="{x + 10}" y="{y + 18}" font-size="11" font-weight="700" fill="#1b2430">{_esc(short)}</text>'
            f'<text x="{x + 10}" y="{y + 35}" font-size="10" fill="#55606b">{_esc(sub)} · {_esc(n["id"])}</text>'
            f"</g>"
        )

    svg_parts.append("</svg>")
    return "".join(svg_parts)


def _render_evidence_graph(props: dict[str, Any], fares_map: dict[str, Any] | None = None) -> str:
    graph = props.get("graph") or {"nodes": [], "edges": [], "summary": {}}
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    summary = graph.get("summary") or {}

    adj: dict[str, set[str]] = {}
    for edge in edges:
        adj.setdefault(edge["source"], set()).add(edge["target"])
        adj.setdefault(edge["target"], set()).add(edge["source"])

    ratio_pct = f"{verified_ratio(summary.get('verified_ratio')) or 0:.0%}"
    kpis = (
        f'<div class="tw-graph-kpis">'
        f'<div class="tw-kpi"><strong class="tw-num">{_esc(str(summary.get("satisfied_requirements", 0)))}/{_esc(str(summary.get("total_requirements", 0)))}</strong>'
        f'<span>{_lbl("要求已满足", "Requests met")}</span></div>'
        f'<div class="tw-kpi"><strong class="tw-num">{_esc(ratio_pct)}</strong>'
        f'<span>{_lbl("安排已核的比例", "Plan checked")}</span></div>'
        f'<div class="tw-kpi"><strong class="tw-num">{_esc(str(summary.get("verified_evidence", 0)))}</strong>'
        f'<span>{_lbl("查过的出处", "Sources checked")}</span></div>'
        f'<div class="tw-kpi"><strong class="tw-num">{_esc(str(summary.get("open_gaps", 0)))}</strong>'
        f'<span>{_lbl("还没核的事", "Still to check")}</span></div>'
        f"</div>"
    )

    filters = (
        f'<div class="tw-filters" role="group" aria-label="Filter graph">'
        f'<button type="button" class="tw-btn subtle" data-graph-view-btn="swimlane" aria-pressed="true">{_lbl("分栏看", "Columns")}</button>'
        f'<button type="button" class="tw-btn subtle" data-graph-view-btn="outline" aria-pressed="false">{_lbl("逐条看", "List")}</button>'
        f'<span class="tw-nav-sep" aria-hidden="true"></span>'
        f'<button type="button" class="tw-btn subtle" data-graph-filter="all" aria-pressed="true">{_lbl("全部", "All")}</button>'
        f'<button type="button" class="tw-btn subtle" data-graph-filter="requirement" aria-pressed="false">{_lbl("要求", "Requests")}</button>'
        f'<button type="button" class="tw-btn subtle" data-graph-filter="evidence" aria-pressed="false">{_lbl("出处", "Sources")}</button>'
        f'<button type="button" class="tw-btn subtle" data-graph-filter="pending" aria-pressed="false">{_lbl("还没核", "Not checked")}</button>'
        f"</div>"
    )

    node_by_id = {n["id"]: n for n in nodes}

    def render_outline_tree() -> str:
        reqs = [n for n in nodes if n["kind"] == "requirement"]
        plans = [n for n in nodes if n["kind"] == "plan_item"]
        pendings = [n for n in nodes if n["kind"] == "pending"]
        branches: list[str] = []
        for req in reqs:
            b_cls = "verified" if req.get("status") == "satisfied" else "gap"
            b_txt = _lbl("已满足", "Met") if req.get("status") == "satisfied" else _lbl("待安排", "Open")
            linked_plans = [node_by_id[nid] for nid in sorted(adj.get(req["id"], ())) if nid in node_by_id and node_by_id[nid]["kind"] == "plan_item"]
            items_li: list[str] = []
            for pl in linked_plans:
                pl_links = [node_by_id[nid] for nid in sorted(adj.get(pl["id"], ())) if nid in node_by_id and node_by_id[nid]["kind"] in ("evidence", "pending")]
                ev_tags = "".join(
                    f' <span class="tw-badge {"verified" if x.get("verified") else ("gap" if x["kind"] == "pending" else "stale")}">{_render_text_with_fares(str(x.get("label") or x["id"]), fares_map)}</span>'
                    for x in pl_links
                )
                items_li.append(f'<li class="tw-outline-item"><span><strong>{_render_text_with_fares(str(pl.get("label") or pl["id"]), fares_map)}</strong></span><span>{ev_tags}</span></li>')
            if not items_li:
                items_li.append(f'<li class="tw-outline-item muted small">{_lbl("还没排进行程", "Not in the plan yet")}</li>')
            branches.append(
                f'<details class="tw-outline-branch" data-outline-kind="requirement" open>'
                f'<summary><span>{_render_text_with_fares(str(req.get("label") or req["id"]), fares_map)} <span class="muted small tw-num">· {_esc(req["id"])}</span></span>'
                f'<span class="tw-badge {b_cls}">{b_txt}</span></summary>'
                f'<ul class="tw-outline-list">{"".join(items_li)}</ul></details>'
            )
        if pendings:
            gap_li = "".join(
                f'<li class="tw-outline-item"><span>{_render_text_with_fares(str(p.get("label") or p["id"]), fares_map)}</span>'
                f'<span class="tw-badge gap">{_lbl("还没核", "Not checked")}</span></li>'
                for p in pendings
            )
            branches.append(
                f'<details class="tw-outline-branch" data-outline-kind="pending" open>'
                f'<summary><span>{_lbl("还没核的事", "Still to check")} ({len(pendings)})</span>'
                f'<span class="tw-badge gap">{_lbl("待核", "Open")}</span></summary>'
                f'<ul class="tw-outline-list">{gap_li}</ul></details>'
            )
        if not branches and plans:
            pl_li = "".join(f'<li class="tw-outline-item"><span>{_render_text_with_fares(str(p.get("label") or p["id"]), fares_map)}</span></li>' for p in plans)
            branches.append(f'<details class="tw-outline-branch" open><summary>{_lbl("行程项", "Plan items")}</summary><ul class="tw-outline-list">{pl_li}</ul></details>')
        return f'<div class="tw-graph-outline" data-graph-pane="outline" hidden>{"".join(branches)}</div>'

    def render_col(kind: str, zh_title: str, en_title: str) -> str:
        items = [n for n in nodes if n["kind"] == kind]
        cards: list[str] = []
        for n in items:
            linked = ",".join(sorted(adj.get(n["id"], ())))
            if kind == "requirement":
                b_cls = "verified" if n.get("status") == "satisfied" else "gap"
                b_txt = _lbl("已满足", "Met") if n.get("status") == "satisfied" else _lbl("待安排", "Open")
            elif kind == "evidence":
                b_cls = "verified" if n.get("verified") else "stale"
                b_txt = _lbl("已核", "Verified") if n.get("verified") else _lbl("待复核", "Stale")
            else:
                b_cls, b_txt = "gap", _lbl("还没核", "Not checked")
            extra = ""
            if kind == "evidence" and n.get("url"):
                extra = f'<div><a href="{_esc(n["url"])}" target="_blank" rel="noopener noreferrer">{_render_text_with_fares(str(n.get("source") or "Source"), fares_map)} ↗</a></div>'
            elif kind == "pending" and n.get("consequence"):
                extra = f'<div class="muted small">{_render_text_with_fares(str(n["consequence"]), fares_map)}</div>'
            elif kind == "requirement" and n.get("quote"):
                extra = f'<div class="muted small">“{_render_text_with_fares(str(n["quote"]), fares_map)}”</div>'
            cards.append(
                f'<div class="tw-graph-node" data-graph-node="{_esc(n["id"])}" data-linked-ids="{_esc(linked)}">'
                f'<div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">'
                f'<strong>{_render_text_with_fares(str(n.get("label") or ""), fares_map)}</strong><span class="tw-badge {b_cls}">{b_txt}</span></div>'
                f'<div class="muted small tw-num">{_esc(n.get("subtype") or kind)} · {_esc(n["id"])}</div>'
                f"{extra}</div>"
            )
        empty = f'<p class="muted small">{_lbl("暂无条目", "None")}</p>' if not cards else ""
        return f'<div data-graph-col="{_esc(kind)}"><h3>{_lbl(zh_title, en_title)}</h3>{"".join(cards)}{empty}</div>'

    cols_html = (
        '<div class="tw-graph-cols">'
        + render_col("requirement", "要求与决定", "Requests and decisions")
        + render_col("evidence", "查过的出处", "Sources checked")
        + render_col("pending", "还没核的事", "Still to check")
        + "</div>"
    )

    return (
        f'<section class="tw-section">'
        f'<div class="tw-section-head"><h2>{_bi(props.get("title"), fares_map=fares_map)}</h2></div>'
        f"{kpis}{filters}"
        f'<div data-graph-pane="swimlane"><div class="tw-graph-svg-wrap">{_render_evidence_graph_svg(graph, fares_map=fares_map)}</div>'
        f"{cols_html}</div>"
        f"{render_outline_tree()}</section>"
    )


def _render_island_body(page: CompiledPage, *, trip_id: str) -> str:
    ir = page.render_ir
    elements = ir.get("elements") or {}
    root = elements.get(ir.get("root", "root")) or {}
    state_obj = ir.get("state") or {}
    controls_state = state_obj.get("controls") or {}
    fares_map = ((state_obj.get("_ledger") or {}).get("fares")) or {}

    banners: list[str] = []
    if page.degraded:
        banners.append(f'<div class="tw-banner warn">{_lbl("已降级为只读已核账本对比表（不阻塞行程提交）。", "Degraded to read-only verified ledger table.")}</div>')
    if page.contains_assumption:
        banners.append(
            f'<div class="tw-banner warn">'
            f'<span><span class="tw-badge assumption">{_lbl("含未核估算", "Contains estimates")}</span> '
            f'{_lbl("标有「未核估算」的条目无官网出处，请在出行前核实。", "Items marked Unverified estimate have no official source; confirm before acting.")}</span>'
            f"</div>"
        )

    sections: list[str] = []
    for cid in root.get("children") or []:
        el = elements.get(cid)
        if not el:
            continue
        etype = el.get("type")
        props = el.get("props") or {}
        if etype == "TripCostWorkbench":
            sections.append(_render_budget_calc(props, controls_state, fares_map=fares_map))
        elif etype == "SpotCardGrid":
            sections.append(_render_spot_cards(props, fares_map=fares_map))
        elif etype == "ComparisonTable":
            sections.append(_render_comparison_table(props, fares_map=fares_map))
        elif etype == "DecisionMatrix":
            sections.append(_render_decision_matrix(props, fares_map=fares_map))
        elif etype == "EvidenceGraphView":
            sections.append(_render_evidence_graph(props, fares_map=fares_map))
        elif etype == "MarkdownNote":
            tone = str(props.get("tone") or "neutral")
            title_h = f"<h3>{_bi(props['title'], fares_map=fares_map)}</h3>" if props.get("title") else ""
            sections.append(f'<section class="tw-section"><div class="tw-note {_esc(tone)}">{title_h}<p>{_bi(props.get("body"), fares_map=fares_map)}</p></div></section>')

    hero_summary = f'<p class="tw-lede">{_bi(ir.get("summary"), fares_map=fares_map)}</p>' if ir.get("summary") else ""
    evidence_drawer = (
        '<aside class="tw-drawer-panel" data-evidence-drawer hidden>'
        '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px">'
        '<strong data-ev-title></strong>'
        f'<button type="button" class="tw-btn subtle" data-ev-close>{_lbl("关闭", "Close")}</button>'
        "</div>"
        '<blockquote style="margin:8px 0;padding:8px 12px;border-left:2px solid var(--ink);background:var(--ground)" data-ev-quote></blockquote>'
        '<div class="muted small tw-num" data-ev-meta></div>'
        f'<p style="margin:8px 0 0"><a data-ev-link href="#" target="_blank" rel="noopener noreferrer">{_lbl("打开原始出处", "Open official source")} ↗</a></p>'
        "</aside>"
    )
    spec_script = f'<script type="application/json" id="tw-spec-{_esc(page.slug)}" class="tw-spec-json">{_safe_json_script(ir)}</script>'

    return (
        f'<div data-tw-island="{_esc(page.slug)}" data-trip-id="{_esc(trip_id)}" data-spec-hash="{_esc(page.spec_hash)}">'
        f'<section class="tw-hero">'
        f'<h1>{_bi(page.title, fares_map=fares_map)}</h1>{hero_summary}</section>'
        f'{"".join(banners)}{"".join(sections)}{evidence_drawer}{spec_script}'
        f"</div>"
    )


def _page_shell(
    *,
    title: dict[str, str],
    trip_title: dict[str, str],
    nav_html: str,
    main_html: str,
    theme_name: str,
    default_lang: str = "zh",
) -> str:
    base_css = themes.style(theme_name)
    titles = {lang: _esc(f"{title[lang]} · {trip_title[lang]}") for lang in ("zh", "en")}
    return with_language(
        f'<!doctype html><html lang="" data-language="" data-title-zh="{titles["zh"]}" data-title-en="{titles["en"]}"><head>'
        f'<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f'<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">'
        f"<title></title>"
        f"<style>{base_css}\n{ISLAND_EXTRA_CSS}</style></head>"
        f'<body data-theme="{_esc(theme_name)}">'
        f'<header class="top"><div class="bar tw-shell">'
        f'<a class="brand" href="index.html">{_bi(trip_title)}</a>'
        f'<div class="lang" role="group" aria-label="Language">'
        f'<button type="button" data-lang-button="zh" aria-pressed="false">中文</button>'
        f'<button type="button" data-lang-button="en" aria-pressed="false">EN</button>'
        f"</div></div>{nav_html}</header>"
        f'<main class="tw-shell">{main_html}</main>'
        f'<footer class="tw-shell">{_lbl("TripWright · 票价和营业时间会变，出发前请看官方页面。", "TripWright · Prices and opening hours change; check the official page before you go.")}</footer>'
        f"<script>{ISLAND_RUNTIME_JS}</script>"
        f"</body></html>",
        default_lang,
    )


def with_language(page_html: str, lang: str) -> str:
    """A rendered canvas page that opens in ``lang``. Both languages are in the page; only the head says which one shows."""
    head = re.match(r'<!doctype html><html lang="[^"]*" data-language="[^"]*" data-title-zh="([^"]*)" data-title-en="([^"]*)">', page_html)
    if head is None:
        return page_html
    html_tag = re.sub(r' lang="[^"]*" data-language="[^"]*"', f' lang="{"zh-CN" if lang == "zh" else "en"}" data-language="{lang}"', head[0], count=1)
    page_html = html_tag + page_html[head.end():]
    page_html = re.sub(r"<title>.*?</title>", lambda _: f"<title>{head[1] if lang == 'zh' else head[2]}</title>", page_html, count=1, flags=re.S)
    return re.sub(r'data-lang-button="(zh|en)" aria-pressed="\w+"',
                  lambda m: f'data-lang-button="{m[1]}" aria-pressed="{"true" if m[1] == lang else "false"}"', page_html)


_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>.*?</script>", re.IGNORECASE | re.DOTALL)


def _assert_no_raw_inline_fare_tokens(html_doc: str, context: str) -> None:
    """Exit invariant: fail fast if any unrendered :fare[...] token (incl. case/NFKC/entity variants) leaks into visible HTML."""
    visible = normalize_fare_text(html.unescape(_SCRIPT_BLOCK_RE.sub("", html_doc)))
    match = INLINE_FARE_LIKE_RE.search(visible)
    if match is not None:
        idx = match.start()
        snippet = visible[max(0, idx - 30):idx + 60]
        raise RuntimeError(f"Unrendered inline :fare[...] token leaked into {context}: {snippet!r}")


def render_canvas_pages(
    compiled_pages: list[CompiledPage],
    *,
    trip_meta: dict[str, Any] | None = None,
    extra_links: list[dict[str, Any]] | None = None,
    theme: str = themes.DEFAULT,
    rules: Policy | None = None,
    include_private: bool = False,
    default_lang: str = "zh",
) -> dict[str, str]:
    """Compile CompiledPage list into dual-deployment offline HTML files + manifest.json."""
    visible = [p for p in compiled_pages if include_private or p.public_share]
    manifest = build_site_manifest(visible, trip_meta=trip_meta, extra_links=extra_links)
    trip_id = manifest["trip_id"]
    trip_title = manifest["title"]
    policy = rules or Policy(blocks=PUBLIC_BLOCKS)

    outputs: dict[str, str] = {}
    findings: dict[str, list[str]] = {}
    for page in visible:
        nav_html = _render_nav(manifest, current_slug=page.slug, bundle_mode=False)
        body_html = _render_island_body(page, trip_id=trip_id)
        page_fares = ((page.render_ir.get("state") or {}).get("_ledger") or {}).get("fares") or {}
        clean_title = {
            "zh": _plain_text_with_fares(str(page.title.get("zh") or page.slug), page_fares),
            "en": _plain_text_with_fares(str(page.title.get("en") or page.slug), page_fares),
        }
        doc_html = _page_shell(
            title=clean_title,
            trip_title=trip_title,
            nav_html=nav_html,
            main_html=body_html,
            theme_name=theme,
            default_lang=default_lang,
        )
        fname = f"{page.slug}.html"
        _assert_no_raw_inline_fare_tokens(doc_html, fname)
        for _, cat in scan_text(doc_html, policy):
            bucket = findings.setdefault(cat, [])
            if fname not in bucket:
                bucket.append(fname)
        outputs[fname] = doc_html

    outputs["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if findings:
        raise ShareBlocked(findings)
    return outputs


def render_canvas_pages_from_records(
    records: list[dict], *, trip_meta: dict, extra_links: list[dict], theme: str, rules: Policy,
) -> tuple[dict[str, str], list[dict]]:
    """Render the committed snapshot without re-resolving prices against a newer ledger."""
    compiled = []
    reserved = {"index", "log", *trip_meta["dates"]}
    for rec in records:
        slug = rec["slug"]
        if not SLUG_RE.fullmatch(slug) or slug in reserved:
            raise ValueError("Invalid or conflicting canvas filename")
        reserved.add(slug)
        compiled.append(CompiledPage(
            slug=slug, kind=rec["kind"], title=rec["title"], pin_nav=bool(rec.get("pin_nav", True)),
            placement=rec.get("placement", "nav"), day=rec.get("day"), public_share=rec["public_share"],
            degraded=rec.get("degraded", False), contains_assumption=rec.get("contains_assumption", False),
            stale_evidence_ids=rec.get("stale_evidence_ids", []), spec_hash=rec["spec_hash"], render_ir=rec["spec"],
            mcp_app_payload=rec.get("mcp_app", {}), miniapp_payload=rec.get("miniapp", {}),
            fallback_markdown=rec.get("fallback_markdown", ""), guard=GuardResult(ok=True),
        ))
    pages = render_canvas_pages(compiled, trip_meta=trip_meta, extra_links=extra_links, theme=theme, rules=rules)
    manifest = json.loads(pages.pop("manifest.json"))
    return pages, manifest["modules"] + manifest["direct_topics"] + manifest["drawer_topics"]


def render_site_preview_bundle(
    compiled_pages: list[CompiledPage],
    *,
    trip_meta: dict[str, Any] | None = None,
    extra_links: list[dict[str, Any]] | None = None,
    theme: str = themes.DEFAULT,
    rules: Policy | None = None,
    default_lang: str = "zh",
) -> str:
    """Render a self-contained single-file multi-page interactive HTML preview bundle."""
    visible = [p for p in compiled_pages if p.public_share]
    if not visible:
        raise ValueError("No compiled public pages to preview")
    manifest = build_site_manifest(visible, trip_meta=trip_meta, extra_links=extra_links)
    trip_id = manifest["trip_id"]
    trip_title = manifest["title"]
    first_slug = visible[0].slug
    nav_html = _render_nav(manifest, current_slug=first_slug, bundle_mode=True)

    views_html: list[str] = []
    for idx, page in enumerate(visible):
        hidden = "" if idx == 0 else " hidden"
        views_html.append(f'<div data-page-view="{_esc(page.slug)}"{hidden}>{_render_island_body(page, trip_id=trip_id)}</div>')

    doc_html = _page_shell(
        title=trip_title,
        trip_title=trip_title,
        nav_html=nav_html,
        main_html="".join(views_html),
        theme_name=theme,
        default_lang=default_lang,
    )
    _assert_no_raw_inline_fare_tokens(doc_html, "preview.html")
    policy = rules or Policy(blocks=PUBLIC_BLOCKS)
    hits = scan_text(doc_html, policy)
    if hits:
        raise ShareBlocked({cat: ["preview.html"] for _, cat in hits})
    return doc_html
