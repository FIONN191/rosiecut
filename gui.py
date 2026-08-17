#!/usr/bin/env python3
"""RosieCut — Fotor 录屏自动剪辑（原生桌面窗口 + 自然语言剪辑）.

界面在一个原生 macOS 窗口里（WKWebView，不是浏览器标签页），内部用本地 HTTP
服务承载页面逻辑。支持用人话说剪辑指令（离线解析；填了 Anthropic API key 就走
Claude 理解更灵活）。也支持命令行透传:  RosieCut --cli input.mp4 -o out.mp4 ...
不用 Tkinter：本机系统 Tk 在部分系统版本上损坏（AppKit 版本检查 panic）。
"""
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import rosiecut
import nl

STATE = {
    "lines": [],       # log lines
    "busy": False,
    "done": False,
    "ok": False,
    "out": None,
    "last_ping": time.time(),
}
LOCK = threading.Lock()

PRESET_KEYS = ("target", "paint_sec", "type_speed", "wait_sec", "last_wait")


app_support_dir = rosiecut.app_support_dir


def reveal(path):
    """Show a finished file in the OS file manager, cross-platform."""
    if sys.platform == "darwin":
        subprocess.run(["open", "-R", path])
    elif sys.platform == "win32":
        subprocess.run(f'explorer /select,"{os.path.normpath(path)}"',
                       creationflags=rosiecut.NO_WINDOW)
    else:
        subprocess.run(["xdg-open", os.path.dirname(path)])


PRESET_DIR = app_support_dir()
PRESET_PATH = os.path.join(PRESET_DIR, "presets.json")
ASSETS_PATH = os.path.join(PRESET_DIR, "assets.json")
HISTORY_PATH = os.path.join(PRESET_DIR, "history.json")
HISTORY_MAX = 200
WINDOW = None      # pywebview window (native mac); None in browser mode
WEBVIEW = None     # the webview module, when a native window is used
DEFAULT_PRESETS = {
    "标准 15 秒": {"target": "15.5", "paint_sec": "1.67", "type_speed": "9",
                  "wait_sec": "0.8", "last_wait": "0.8"},
    "自动节拍": {"target": "", "paint_sec": "1.67", "type_speed": "9",
                "wait_sec": "0.8", "last_wait": "0.8"},
    "快节奏": {"target": "", "paint_sec": "1.2", "type_speed": "12",
              "wait_sec": "0.6", "last_wait": "0.6"},
}


def load_presets():
    try:
        with open(PRESET_PATH) as f:
            d = json.load(f)
            if isinstance(d, dict) and d:
                return d
    except Exception:
        pass
    save_presets(DEFAULT_PRESETS)
    return dict(DEFAULT_PRESETS)


def save_presets(d):
    os.makedirs(PRESET_DIR, exist_ok=True)
    with open(PRESET_PATH, "w") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def load_history():
    """Past cuts, newest first."""
    try:
        with open(HISTORY_PATH) as f:
            d = json.load(f)
            return d if isinstance(d, list) else []
    except Exception:
        return []


def save_history(items):
    os.makedirs(PRESET_DIR, exist_ok=True)
    with open(HISTORY_PATH, "w") as f:
        json.dump(items[:HISTORY_MAX], f, ensure_ascii=False, indent=1)


def add_history(rec):
    items = load_history()
    items.insert(0, rec)
    save_history(items)


def history_view():
    """History plus whether each output file is still on disk."""
    items = load_history()
    for it in items:
        it["out_exists"] = bool(it.get("out")) and os.path.isfile(it["out"])
        it["name"] = os.path.basename(it.get("src") or "")
        it["out_name"] = os.path.basename(it.get("out") or "")
    return items


ASSET_KINDS = {"precomp": ("预合成动画", rosiecut.PRECOMP_NAME),
               "watermark": ("fotor 水印", rosiecut.WATERMARK_NAME)}


def load_asset_overrides():
    try:
        with open(ASSETS_PATH) as f:
            d = json.load(f)
            return {k: v for k, v in d.items() if k in ASSET_KINDS and v}
    except Exception:
        return {}


def load_sizes():
    """Overlay artwork widths (% of frame width), remembered between runs."""
    sz = {"precomp": rosiecut.PRECOMP_PCT, "watermark": rosiecut.WATERMARK_PCT}
    try:
        with open(ASSETS_PATH) as f:
            d = (json.load(f) or {}).get("sizes") or {}
        for k in sz:
            v = float(d.get(k, sz[k]))
            if 1 <= v <= 100:
                sz[k] = v
    except Exception:
        pass
    return sz


def save_assets_file(**kw):
    """Merge-write assets.json (paths under keys, sizes under 'sizes')."""
    try:
        with open(ASSETS_PATH) as f:
            d = json.load(f) or {}
    except Exception:
        d = {}
    for k, v in kw.items():
        if k == "sizes":
            d.setdefault("sizes", {}).update(v)
        else:
            d[k] = v
    os.makedirs(PRESET_DIR, exist_ok=True)
    with open(ASSETS_PATH, "w") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def resolve_assets():
    """{kind: {label, path or None}} — saved override first, then drop folders."""
    over = load_asset_overrides()
    return {k: {"label": label,
                "path": rosiecut.find_asset(name, over.get(k))}
            for k, (label, name) in ASSET_KINDS.items()}


def log(msg):
    with LOCK:
        STATE["lines"].append(str(msg))


class _Args:
    def __init__(self, target, paint_sec, type_speed, wait_sec, last_wait_sec):
        self.target = target
        self.paint_sec = paint_sec
        self.type_speed = type_speed
        self.wait_sec = wait_sec
        self.last_wait_sec = last_wait_sec


def worker(src, args, mode="natural", overlay=True, sizes=None):
    t0 = time.time()
    sz = load_sizes()
    sz.update({k: v for k, v in (sizes or {}).items() if v})
    rec = {"id": f"{t0:.3f}", "ts": t0, "src": src, "out": None, "mode": mode,
           "overlay": bool(overlay), "sizes": dict(sz), "ok": False, "err": "",
           "params": {"target": "" if args.target is None else args.target,
                      "paint_sec": args.paint_sec, "type_speed": args.type_speed,
                      "wait_sec": args.wait_sec, "last_wait": args.last_wait_sec}}
    try:
        base = os.path.splitext(os.path.basename(src))[0]
        out_dir = os.path.dirname(src)
        suffix = "_part1.mp4" if mode == "natural" else "_part1_广告.mp4"
        out = rosiecut.unique_path(os.path.join(out_dir, f"{base}{suffix}"))
        cache = os.path.join(out_dir, f"{base}_metrics.npz")

        log(f"分析录屏（首次约 1-2 分钟）: {os.path.basename(src)}")
        metrics, fps, W, H, times = rosiecut.analyze(src, cache, log=log)
        log(f"源分辨率: {W}×{H}")
        rec["res"] = f"{W}×{H}"
        runs = rosiecut.classify(metrics, fps)
        segs = rosiecut.plan(runs, fps, args, times)
        total = sum(s["out"] for s in segs)
        log(f"分段计划: {len(segs)} 段, 输出约 {total:.1f}s")
        rec.update(segs=len(segs), dur=round(total, 2))
        for s in segs:
            log(f"  {s['kind']:5s} {s['start']:7.2f}-{s['end']:7.2f}s"
                f"  x{s['speed']:<6.2f} -> {s['out']:.2f}s")
        crop = rosiecut.detect_crop(src, runs, fps, W, H)
        log(f"裁剪: {crop[0]}x{crop[1]}+{crop[2]}+{crop[3]}")
        warn = rosiecut.upscale_warning(crop)
        if warn:
            log(warn)
        dims, precomp, watermark = {}, None, None
        if mode == "natural":
            log("自然流版本：测量等待段压暗系数，替换为无 logo 画面…")
            dims = rosiecut.measure_dim(src, segs, metrics)
            log(f"  已替换 {len(dims)} 个等待段（fotor logo/进度条/文字已去除）")
            if overlay:
                a = resolve_assets()
                precomp, watermark = a["precomp"]["path"], a["watermark"]["path"]
                for kind in ("precomp", "watermark"):
                    p = a[kind]["path"]
                    log(f"  {a[kind]['label']}: "
                        + (os.path.basename(p) if p else "未找到，跳过叠加"))
                if precomp:
                    log(f"  预合成动画铺在除末拍外的等待节拍、居中（时长与节拍一致，"
                        f"宽度 {sz['precomp']:.0f}% 画面宽）")
                if watermark:
                    log(f"  最后一个等待节拍只放 fotor 水印、居中（宽度 "
                        f"{sz['watermark']:.0f}% 画面宽）")
        else:
            log("广告版本：保留 fotor logo 等待画面")
        log("渲染中…")
        rosiecut.render(src, segs, crop, out, dims=dims, precomp=precomp,
                        watermark=watermark, precomp_pct=sz["precomp"],
                        watermark_pct=sz["watermark"])
        log(f"✅ 完成: {out}")
        rec.update(ok=True, out=out, secs=round(time.time() - t0, 1))
        add_history(rec)
        with LOCK:
            STATE.update(busy=False, done=True, ok=True, out=out)
    except Exception as e:
        log("❌ 出错了:\n" + traceback.format_exc())
        rec.update(err=f"{type(e).__name__}: {e}"[:300],
                   secs=round(time.time() - t0, 1))
        add_history(rec)
        with LOCK:
            STATE.update(busy=False, done=True, ok=False)


PAGE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<title>RosieCut 自动剪辑</title>
<style>
 body{font-family:-apple-system,"PingFang SC",sans-serif;background:#111;color:#eee;
      max-width:640px;margin:40px auto;padding:0 20px}
 h1{font-size:22px} .sub{color:#888;font-size:13px;margin-bottom:24px}
 .row{display:flex;gap:8px;margin-bottom:14px;align-items:center}
 input[type=text]{flex:1;background:#1c1c1e;border:1px solid #333;color:#eee;
      border-radius:8px;padding:10px;font-size:13px}
 .opts{display:flex;gap:14px;margin-bottom:18px;flex-wrap:wrap}
 .opts label{font-size:13px;color:#aaa}
 .opts input{width:64px;background:#1c1c1e;border:1px solid #333;color:#eee;
      border-radius:6px;padding:6px;margin-left:6px}
 button{background:#2b2b2e;color:#eee;border:1px solid #444;border-radius:8px;
      padding:10px 16px;font-size:14px;cursor:pointer}
 button:hover{background:#3a3a3e} button:disabled{opacity:.4;cursor:default}
 #go{background:#0a84ff;border-color:#0a84ff;width:100%;font-weight:600}
 #log{background:#000;border:1px solid #333;border-radius:8px;padding:12px;
      height:300px;overflow-y:auto;font:11px Menlo,monospace;white-space:pre-wrap;
      margin-top:18px}
 #reveal{width:100%;margin-top:10px;display:none;background:#30d158;
      border-color:#30d158;color:#000;font-weight:600}
 .nl{display:flex;gap:8px;margin-bottom:8px}
 .nl input{flex:1}
 #nlmsg{font-size:12px;color:#0a84ff;min-height:16px;margin-bottom:14px}
 .preset{display:flex;gap:8px;align-items:center;margin-bottom:14px}
 .preset span{font-size:13px;color:#aaa}
 .preset select{flex:1;background:#1c1c1e;border:1px solid #333;color:#eee;
      border-radius:8px;padding:9px;font-size:13px}
 .preset input{background:#1c1c1e;border:1px solid #333;color:#eee;
      border-radius:8px;padding:9px;font-size:13px}
 .preset button{padding:9px 12px;font-size:13px}
 .mode{display:flex;gap:16px;align-items:center;margin-bottom:14px;
      background:#1c1c1e;border:1px solid #333;border-radius:8px;padding:10px 12px}
 .mode>span{font-size:13px;color:#aaa}
 .mode label{font-size:13px;color:#eee;display:flex;align-items:center;gap:6px;
      cursor:pointer}
 .mode small{color:#888}
 .ov{background:#1c1c1e;border:1px solid #333;border-radius:8px;padding:10px 12px;
      margin-bottom:14px}
 .ov>label{font-size:13px;color:#eee;display:flex;align-items:center;gap:6px;
      cursor:pointer}
 .ov .paths{margin:8px 0 0 22px;font-size:12px;color:#888}
 .ov .paths div{display:flex;align-items:center;gap:8px;margin-top:5px}
 .ov .paths span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 .ov .paths button{padding:4px 8px;font-size:11px}
 .ov.off{opacity:.45}
 body.drag{outline:2px dashed #0a84ff;outline-offset:-10px}
 #drophint{display:none;font-size:12px;color:#0a84ff;margin:-8px 0 12px 2px}
 body.drag #drophint{display:block}
 #dropmsg{font-size:12px;color:#888;margin:-8px 0 12px 2px;min-height:15px}
 #histbox{margin-top:18px}
 #histbox summary{font-size:13px;color:#aaa}
 #histhead{display:flex;justify-content:space-between;align-items:center;
      margin:10px 0 6px}
 #histhead small{color:#666;font-size:11px}
 #histhead button{padding:4px 9px;font-size:11px}
 .h{border:1px solid #2a2a2c;border-radius:8px;padding:8px 10px;margin-bottom:6px;
      background:#161618}
 .h .t{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
 .h .name{font-size:13px;color:#eee;overflow:hidden;text-overflow:ellipsis;
      white-space:nowrap;max-width:100%}
 .h .when{font:11px Menlo,monospace;color:#777}
 .h .tag{font-size:11px;padding:1px 6px;border-radius:4px;background:#2b2b2e;color:#bbb}
 .h .tag.nat{background:#123a1c;color:#7ee29a} .h .tag.ad{background:#3a2a12;color:#e2b87e}
 .h .tag.bad{background:#3a1414;color:#ff9b9b}
 .h .meta{font-size:11px;color:#777;margin-top:3px;word-break:break-all}
 .h .acts{display:flex;gap:6px;margin-top:7px}
 .h .acts button{padding:4px 9px;font-size:11px}
 .h .acts button:disabled{opacity:.35}
 #histempty{font-size:12px;color:#666;padding:6px 2px}
 .ov .sizes{margin:8px 0 0 22px;display:flex;gap:14px;align-items:center;
      flex-wrap:wrap}
 .ov .sizes label{font-size:12px;color:#aaa}
 .ov .sizes input{width:48px;background:#111;border:1px solid #333;color:#eee;
      border-radius:6px;padding:4px 6px;margin:0 4px 0 6px;font-size:12px}
 .ov .sizes small{color:#666;font-size:11px}
 details{margin-bottom:14px} summary{font-size:12px;color:#888;cursor:pointer}
 #apikey{width:100%;margin-top:8px}
</style></head><body>
<h1>RosieCut 自动剪辑</h1>
<div class="sub">Fotor 录屏 → 涂抹演示成片（1080×1920 · 30fps · 无音轨）。用人话说怎么剪。</div>
<div class="row">
  <input type="text" id="src" placeholder="把录屏拖进窗口，或选择/粘贴文件路径…">
  <button onclick="pick()">选择文件…</button>
</div>
<div id="drophint">松手即载入录屏</div>
<div id="dropmsg"></div>
<div class="nl">
  <input type="text" id="nl" placeholder="用人话说：涂抹2秒、打字快一点、总时长15秒…"
         onkeydown="if(event.key==='Enter')applyNl()">
  <button onclick="applyNl()">应用</button>
</div>
<div id="nlmsg"></div>
<div class="preset">
  <span>预设</span>
  <select id="presetSel" onchange="applyPreset()"></select>
  <input type="text" id="presetName" placeholder="预设名" style="width:96px">
  <button onclick="savePreset()">保存当前</button>
  <button onclick="delPreset()">删除</button>
</div>
<div class="mode">
  <span>成片版本</span>
  <label><input type="radio" name="mode" value="natural" checked onchange="syncOv()">
    自然流 <small>去掉 fotor logo/进度条/文字</small></label>
  <label><input type="radio" name="mode" value="ad" onchange="syncOv()">
    广告 <small>保留原画面</small></label>
</div>
<div class="ov" id="ovbox">
  <label><input type="checkbox" id="overlay" checked onchange="syncOv()">
    叠加预合成动画 + fotor 水印 <small>（仅自然流：动画铺在除末拍外的等待节拍，末拍只放水印，都居中）</small></label>
  <div class="sizes">
    <label>动画大小<input id="precomp_size">%</label>
    <label>水印大小<input id="watermark_size">%</label>
    <button onclick="resetSizes()">恢复默认</button>
    <small id="sizehint"></small>
    <small>占画面宽度（按素材里图形本身的宽度算）</small>
  </div>
  <div class="paths" id="ovpaths"></div>
</div>
<div class="opts">
  <label>目标时长(秒)<input id="target" value="" placeholder="自动"></label>
  <label>涂抹段(秒)<input id="paint_sec" value="1.67"></label>
  <label>打字倍速<input id="type_speed" value="9"></label>
  <label>等待节拍(秒)<input id="wait_sec" value="0.8"></label>
  <label>收尾(秒)<input id="last_wait" value="0.8"></label>
</div>
<details>
  <summary>高级：接入 Claude API（可选，理解更灵活）</summary>
  <input type="text" id="apikey" placeholder="Anthropic API key（留空则用离线解析，不联网）">
</details>
<button id="go" onclick="run()">开始剪辑</button>
<div id="log"></div>
<button id="reveal" onclick="post('/reveal')">在访达中显示成片</button>
<details id="histbox">
  <summary>历史记录 <span id="histcount"></span></summary>
  <div id="histhead">
    <small>点「载入」把当时的文件和参数原样填回上面</small>
    <button onclick="clearHist()">清空</button>
  </div>
  <div id="histlist"></div>
</details>
<script>
let seen=0, timer=null;
const $=id=>document.getElementById(id);
async function post(u,d){const r=await fetch(u,{method:'POST',
  headers:{'Content-Type':'application/json'},body:JSON.stringify(d||{})});
  return r.json();}
async function pick(){const r=await post('/pick');if(r.path)dropped(r.path,r.name);}
// drag & drop: the native window hands the real path to python (which calls
// dropped() directly); in browser mode we resolve the name to a path server-side
function dropped(p,name){$('src').value=p;
  $('dropmsg').textContent=p?'已载入：'+(name||p):'';}
let dragDepth=0;
function setDrag(on){document.body.classList.toggle('drag',on);}
window.addEventListener('dragenter',e=>{e.preventDefault();dragDepth++;setDrag(true);});
window.addEventListener('dragover',e=>{e.preventDefault();});
window.addEventListener('dragleave',e=>{if(--dragDepth<=0){dragDepth=0;setDrag(false);}});
window.addEventListener('drop',async e=>{
  e.preventDefault();dragDepth=0;setDrag(false);
  const f=(e.dataTransfer.files||[])[0];
  if(!f){$('dropmsg').textContent='没识别到文件';return;}
  $('dropmsg').textContent='读取「'+f.name+'」…';
  const r=await post('/drop_resolve',{name:f.name,size:f.size});
  if(r.path)dropped(r.path,r.name); else $('dropmsg').textContent=r.error||'载入失败';
});
function curParams(){return {target:$('target').value,paint_sec:$('paint_sec').value,
  type_speed:$('type_speed').value,wait_sec:$('wait_sec').value,
  last_wait_sec:$('last_wait').value};}
let PRESETS={};
function fillPresetSel(sel){const s=$('presetSel');s.innerHTML='<option value="">— 选择预设 —</option>';
  for(const n in PRESETS){const o=document.createElement('option');o.value=n;o.textContent=n;
    if(n===sel)o.selected=true;s.appendChild(o);}}
async function loadPresets(){const r=await (await fetch('/presets')).json();
  PRESETS=r.presets||{};fillPresetSel();}
function applyPreset(){const n=$('presetSel').value;if(!n||!PRESETS[n])return;
  const p=PRESETS[n];for(const k of ['target','paint_sec','type_speed','wait_sec','last_wait'])
    if(k in p)$(k).value=p[k];$('nlmsg').textContent='已套用预设：'+n;}
async function savePreset(){const n=$('presetName').value.trim();
  if(!n){$('nlmsg').textContent='请先填预设名';return;}
  const c=curParams();const params={target:c.target,paint_sec:c.paint_sec,
    type_speed:c.type_speed,wait_sec:c.wait_sec,last_wait:c.last_wait_sec};
  const r=await post('/preset_save',{name:n,params:params});
  if(r.error){$('nlmsg').textContent=r.error;return;}
  PRESETS=r.presets;fillPresetSel(n);$('presetName').value='';
  $('nlmsg').textContent='已保存预设：'+n;}
async function delPreset(){const n=$('presetSel').value;
  if(!n){$('nlmsg').textContent='先选一个预设再删';return;}
  const r=await post('/preset_delete',{name:n});PRESETS=r.presets;fillPresetSel();
  $('nlmsg').textContent='已删除预设：'+n;}
loadPresets();
let ASSETS={};
function isNatural(){return document.querySelector('input[name=mode]:checked').value==='natural';}
function renderAssets(){
  const box=$('ovpaths');box.innerHTML='';
  for(const k in ASSETS){const a=ASSETS[k];
    const row=document.createElement('div');
    const ok=!!a.path;
    row.innerHTML='<span>'+(ok?'✓ ':'✗ ')+a.label+'：'+(ok?a.path:'未找到')+'</span>';
    const b=document.createElement('button');b.textContent='选择…';
    b.onclick=async()=>{const r=await post('/asset_pick',{kind:k});
      if(r.assets){ASSETS=r.assets;renderAssets();}};
    row.appendChild(b);box.appendChild(row);}
}
let DEFSIZES={};
function showSizes(s){for(const k of ['precomp','watermark'])
  if(s[k])$(k+'_size').value=Math.round(s[k]*10)/10;}
function resetSizes(){showSizes(DEFSIZES);}
async function loadAssets(){const r=await (await fetch('/assets')).json();
  ASSETS=r.assets||{};renderAssets();
  DEFSIZES=r.defaults||{};
  if(r.sizes)showSizes(r.sizes);
  if(r.defaults)$('sizehint').textContent=
    `默认 ${r.defaults.precomp} / ${r.defaults.watermark}`;}
function syncOv(){const nat=isNatural();
  $('overlay').disabled=!nat;
  $('ovbox').classList.toggle('off',!nat||!$('overlay').checked);}
loadAssets();syncOv();
async function applyNl(){
  const text=$('nl').value.trim(); if(!text)return;
  $('nlmsg').textContent='理解中…';
  const r=await post('/nl',{text:text,api_key:$('apikey').value.trim(),cur:curParams()});
  if(r.error){$('nlmsg').textContent=r.error;return;}
  const map={target:'target',paint_sec:'paint_sec',type_speed:'type_speed',
    wait_sec:'wait_sec',last_wait_sec:'last_wait'};
  for(const k in r.params){const el=$(map[k]);
    if(el)el.value=(r.params[k]===null?'':r.params[k]);}
  $('nlmsg').textContent=(r.engine==='claude'?'🤖 ':'⚙️ ')+r.summary;
  $('nl').value='';
}
async function run(){
  const d={src:$('src').value.trim(),target:$('target').value,
    paint_sec:$('paint_sec').value,type_speed:$('type_speed').value,
    wait_sec:$('wait_sec').value,last_wait:$('last_wait').value,
    mode:document.querySelector('input[name=mode]:checked').value,
    overlay:$('overlay').checked,
    precomp_size:$('precomp_size').value,
    watermark_size:$('watermark_size').value};
  if(!d.src){alert('请先选择录屏文件');return;}
  const r=await post('/run',d);
  if(r.error){alert(r.error);return;}
  $('go').disabled=true;$('go').textContent='剪辑中…';$('reveal').style.display='none';
  seen=0;$('log').textContent='';
  timer=setInterval(poll,700);
}
async function poll(){
  const r=await (await fetch('/log?since='+seen)).json();
  if(r.lines.length){$('log').textContent+=r.lines.join('\\n')+'\\n';
    $('log').scrollTop=$('log').scrollHeight;seen=r.n;}
  if(r.done){clearInterval(timer);$('go').disabled=false;$('go').textContent='开始剪辑';
    if(r.ok)$('reveal').style.display='block';
    loadHist();}
}
let HIST=[];
function fmtWhen(ts){const d=new Date(ts*1000), p=n=>String(n).padStart(2,'0');
  return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} `
    + `${p(d.getHours())}:${p(d.getMinutes())}`;}
async function loadHist(){const r=await (await fetch('/history')).json();
  HIST=r.items||[];renderHist();}
function renderHist(){
  const box=$('histlist');box.innerHTML='';
  $('histcount').textContent=HIST.length?`（${HIST.length}）`:'';
  if(!HIST.length){box.innerHTML='<div id="histempty">还没有剪辑记录</div>';return;}
  HIST.forEach((h,i)=>{
    const d=document.createElement('div');d.className='h';
    const ok=h.ok, tag=ok?(h.mode==='natural'?'<span class="tag nat">自然流</span>'
      :'<span class="tag ad">广告</span>'):'<span class="tag bad">失败</span>';
    const size=ok&&h.overlay?`动画${Math.round(h.sizes.precomp)}% 水印${Math.round(h.sizes.watermark)}%`
      :(ok?'未叠加':'');
    const info=ok?`${h.segs||'?'} 段 · ${h.dur||'?'}s · ${h.res||''} · 用时${h.secs||'?'}s`
      :(h.err||'出错');
    d.innerHTML=`<div class="t"><span class="when">${fmtWhen(h.ts)}</span>${tag}`
      +`<span class="name">${h.name||''}</span></div>`
      +`<div class="meta">${info}${size?' · '+size:''}`
      +(ok?`<br>成片：${h.out_name||''}${h.out_exists?'':' <span style="color:#ff9b9b">(已不在原位置)</span>'}`:'')
      +`</div>`;
    const acts=document.createElement('div');acts.className='acts';
    const b1=document.createElement('button');b1.textContent='载入';
    b1.onclick=()=>histApply(i);acts.appendChild(b1);
    if(ok){const b2=document.createElement('button');b2.textContent='显示成片';
      b2.disabled=!h.out_exists;
      b2.onclick=async()=>{const r=await post('/history_reveal',{id:h.id});
        if(r.error)alert(r.error);};acts.appendChild(b2);}
    const b3=document.createElement('button');b3.textContent='删除';
    b3.onclick=async()=>{const r=await post('/history_delete',{id:h.id});
      HIST=r.items||[];renderHist();};acts.appendChild(b3);
    d.appendChild(acts);box.appendChild(d);
  });
}
function histApply(i){
  const h=HIST[i];if(!h)return;
  $('src').value=h.src||'';
  $('dropmsg').textContent=h.src?'已载入：'+(h.name||h.src):'';
  const p=h.params||{};
  for(const [k,id] of [['target','target'],['paint_sec','paint_sec'],
      ['type_speed','type_speed'],['wait_sec','wait_sec'],['last_wait','last_wait']])
    if(p[k]!==undefined&&p[k]!==null)$(id).value=p[k];
  const r=document.querySelector(`input[name=mode][value="${h.mode||'natural'}"]`);
  if(r)r.checked=true;
  $('overlay').checked=h.overlay!==false;
  if(h.sizes){showSizes(h.sizes);}
  syncOv();
  $('nlmsg').textContent='已载入历史记录的文件与参数';
  window.scrollTo({top:0,behavior:'smooth'});
}
async function clearHist(){if(!HIST.length)return;
  if(!confirm('清空所有剪辑记录？成片文件不会被删除。'))return;
  const r=await post('/history_clear');HIST=r.items||[];renderHist();}
loadHist();
setInterval(()=>fetch('/ping',{method:'POST'}),2000);
</script></body></html>"""


DROPPED = {}        # {filename: (path, timestamp)} — real paths from the native window
VIDEO_EXT = (".mp4", ".mov", ".m4v")


def on_native_drop(event):
    """Native-window drop: pywebview hands us the real filesystem path."""
    try:
        for f in (event.get("dataTransfer") or {}).get("files") or []:
            p = f.get("pywebviewFullPath")
            if p and os.path.isfile(p):
                with LOCK:
                    DROPPED[os.path.basename(p)] = (p, time.time())
                if WINDOW:
                    WINDOW.evaluate_js(
                        "window.dropped && dropped(%s,%s)"
                        % (json.dumps(p), json.dumps(os.path.basename(p))))
    except Exception:
        log("拖入处理失败:\n" + traceback.format_exc())


def register_drop():
    """Ask the native window for drop events (no-op in browser mode)."""
    if not WINDOW:
        return
    try:
        from webview.dom import DOMEventHandler
        body = WINDOW.dom.get_element("body")
        body.events.dragover += DOMEventHandler(lambda e: None, prevent_default=True)
        body.events.drop += DOMEventHandler(on_native_drop, prevent_default=True)
    except Exception:
        pass    # browser fallback still resolves drops by name


def search_file(name, size=None, budget=4.0):
    """Browser mode gets no path from a drop — find the file by name ourselves.

    Looks in the folder last used, then the usual media folders; a size match
    settles same-name collisions.
    """
    if not name.lower().endswith(VIDEO_EXT):
        return None
    roots, seen = [], set()
    for d in ([load_last_dir()] + [os.path.expanduser(f"~/{x}") for x in
                                  ("Desktop", "Downloads", "Movies", "Videos",
                                   "Documents")]):
        if d and os.path.isdir(d) and d not in seen:
            seen.add(d)
            roots.append(d)
    deadline, hits = time.time() + budget, []
    for root in roots:
        for cur, dirs, files in os.walk(root):
            if time.time() > deadline:
                break
            if cur[len(root):].count(os.sep) >= 3:
                dirs[:] = []
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            if name in files:
                p = os.path.join(cur, name)
                if size is None or abs(os.path.getsize(p) - int(size)) < 2:
                    return p
                hits.append(p)
    return hits[0] if len(hits) == 1 else None


def load_last_dir():
    try:
        with open(ASSETS_PATH) as f:
            return (json.load(f) or {}).get("last_dir")
    except Exception:
        return None


def pick_movie(prompt):
    """Native OS file picker returning a real path (a browser's file input can't).

    Works in both the native-window and browser modes.
    """
    if sys.platform == "darwin":
        r = subprocess.run(
            ["osascript", "-e",
             f'POSIX path of (choose file with prompt "{prompt}"'
             ' of type {"public.movie"})'],
            capture_output=True, text=True)
        return r.stdout.strip() or None if r.returncode == 0 else None
    if sys.platform == "win32":
        ps = ("Add-Type -AssemblyName System.Windows.Forms;"
              "$f=New-Object System.Windows.Forms.OpenFileDialog;"
              f"$f.Title='{prompt}';"
              "$f.Filter='Videos|*.mp4;*.mov;*.m4v;*.MP4;*.MOV|All files|*.*';"
              "if($f.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK)"
              "{[Console]::Out.Write($f.FileName)}")
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps],
                           capture_output=True, text=True,
                           creationflags=rosiecut.NO_WINDOW)
        return r.stdout.strip() or None
    return None


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index"):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/log"):
            since = 0
            if "since=" in self.path:
                try:
                    since = int(self.path.split("since=")[1])
                except ValueError:
                    pass
            with LOCK:
                self._json({"lines": STATE["lines"][since:],
                            "n": len(STATE["lines"]), "done": STATE["done"],
                            "ok": STATE["ok"]})
        elif self.path == "/presets":
            self._json({"presets": load_presets()})
        elif self.path == "/history":
            self._json({"items": history_view()})
        elif self.path == "/assets":
            self._json({"assets": resolve_assets(), "sizes": load_sizes(),
                        "defaults": {"precomp": rosiecut.PRECOMP_PCT,
                                     "watermark": rosiecut.WATERMARK_PCT}})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path == "/ping":
            with LOCK:
                STATE["last_ping"] = time.time()
            self._json({"ok": True})
        elif self.path == "/asset_pick":
            kind = (self._read().get("kind") or "").strip()
            if kind not in ASSET_KINDS:
                self._json({"error": "未知素材"})
                return
            path = pick_movie(f"选择{ASSET_KINDS[kind][0]}素材")
            if path:
                save_assets_file(**{kind: path})
            self._json({"assets": resolve_assets(), "sizes": load_sizes()})
        elif self.path == "/pick":
            p = pick_movie("选择手机录屏")
            if p:
                save_assets_file(last_dir=os.path.dirname(p))
            self._json({"path": p, "name": os.path.basename(p or "")})
        elif self.path == "/drop_resolve":
            d = self._read()
            name = os.path.basename((d.get("name") or "").strip())
            if not name:
                self._json({"error": "没有识别到文件"})
                return
            with LOCK:                       # native window already knows the path
                hit = DROPPED.pop(name, None)
            path = hit[0] if hit else search_file(name, d.get("size"))
            if not path:
                self._json({"error": f"没找到「{name}」的位置，请点「选择文件…」"})
                return
            save_assets_file(last_dir=os.path.dirname(path))
            self._json({"path": path, "name": os.path.basename(path)})
        elif self.path == "/run":
            d = self._read()
            src = d.get("src", "")
            if not os.path.isfile(src):
                self._json({"error": f"文件不存在: {src}"})
                return
            try:
                target = float(d["target"]) if str(d.get("target", "")).strip() else None
                args = _Args(target, float(d["paint_sec"]), float(d["type_speed"]),
                             float(d["wait_sec"]), float(d["last_wait"]))
            except (KeyError, ValueError):
                self._json({"error": "参数必须是数字"})
                return
            mode = d.get("mode")
            if mode not in ("natural", "ad"):
                mode = "natural"
            with LOCK:
                if STATE["busy"]:
                    self._json({"error": "正在剪辑中"})
                    return
                STATE.update(busy=True, done=False, ok=False, out=None, lines=[])
            sizes = {}
            for k in ("precomp", "watermark"):
                try:
                    v = float(str(d.get(f"{k}_size", "")).strip())
                    if 1 <= v <= 100:
                        sizes[k] = v
                except ValueError:
                    pass
            if sizes:
                save_assets_file(sizes=sizes)
            threading.Thread(target=worker,
                             args=(src, args, mode, bool(d.get("overlay", True)),
                                   sizes),
                             daemon=True).start()
            self._json({"ok": True})
        elif self.path == "/nl":
            d = self._read()
            text = (d.get("text") or "").strip()
            if not text:
                self._json({"error": "请输入指令"})
                return
            cur = d.get("cur") or {}

            def f(key, default):
                v = str(cur.get(key, "")).strip()
                try:
                    return float(v)
                except ValueError:
                    return default
            args = _Args(f("target", None) if str(cur.get("target", "")).strip()
                         else None, f("paint_sec", 1.67), f("type_speed", 9.0),
                         f("wait_sec", 0.8), f("last_wait_sec", 0.8))
            try:
                overrides, summary, engine = nl.parse(text, d.get("api_key") or None)
                nl.apply_overrides(args, overrides)
            except Exception as e:
                self._json({"error": f"解析失败: {e}"})
                return
            self._json({"params": {"target": args.target, "paint_sec": args.paint_sec,
                                   "type_speed": args.type_speed, "wait_sec": args.wait_sec,
                                   "last_wait_sec": args.last_wait_sec},
                        "summary": summary, "engine": engine})
        elif self.path == "/preset_save":
            d = self._read()
            name = (d.get("name") or "").strip()
            if not name:
                self._json({"error": "请填预设名"})
                return
            params = d.get("params") or {}
            presets = load_presets()
            presets[name] = {k: str(params.get(k, "")) for k in PRESET_KEYS}
            save_presets(presets)
            self._json({"presets": presets})
        elif self.path == "/preset_delete":
            name = (self._read().get("name") or "").strip()
            presets = load_presets()
            presets.pop(name, None)
            save_presets(presets)
            self._json({"presets": presets})
        elif self.path == "/reveal":
            with LOCK:
                out = STATE["out"]
            if out:
                reveal(out)
            self._json({"ok": True})
        elif self.path == "/history_delete":
            hid = str(self._read().get("id") or "")
            save_history([it for it in load_history() if it.get("id") != hid])
            self._json({"items": history_view()})
        elif self.path == "/history_clear":
            save_history([])
            self._json({"items": []})
        elif self.path == "/history_reveal":
            hid = str(self._read().get("id") or "")
            # only ever reveal a path this app itself recorded
            it = next((h for h in load_history() if h.get("id") == hid), None)
            out = (it or {}).get("out")
            if not out or not os.path.isfile(out):
                self._json({"error": "成片已不在原位置（被移动或删除）"})
                return
            reveal(out)
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)

    def log_message(self, *a):  # silence request logging
        pass


def watchdog(srv):
    """Browser mode: quit once the tab has been closed a while and nothing runs."""
    while True:
        time.sleep(5)
        with LOCK:
            idle = time.time() - STATE["last_ping"]
            busy = STATE["busy"]
        if idle > 90 and not busy:
            os._exit(0)


def run_gui():
    # Local HTTP server carries the page + actions. On macOS a native WKWebView
    # window (pywebview) displays it — a real desktop app window. On Windows /
    # Linux we open the default browser (keeps packaging free of native GUI deps).
    global WINDOW, WEBVIEW
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    # wait until the server answers before showing anything (never loads blank)
    import urllib.request
    for _ in range(50):
        try:
            urllib.request.urlopen(url, timeout=0.2).read()
            break
        except Exception:
            time.sleep(0.1)
    print(f"RosieCut running at {url}", flush=True)

    if sys.platform == "darwin":
        try:
            import webview
            WEBVIEW = webview
            WINDOW = webview.create_window("RosieCut 自动剪辑", url,
                                           width=720, height=820,
                                           min_size=(560, 640))
            # a drop listener has to exist before the drop happens: only then does
            # pywebview capture the dragged paths and pass them through to python
            WINDOW.events.loaded += register_drop
            webview.start()      # blocks until the window is closed
            os._exit(0)          # closing the window quits the app
        except Exception:
            WINDOW = WEBVIEW = None

    # browser mode (Windows/Linux, or native GUI unavailable)
    import webbrowser
    threading.Thread(target=watchdog, args=(srv,), daemon=True).start()
    webbrowser.open(url)
    srv.serve_forever()


def main():
    if "--cli" in sys.argv:
        sys.argv = [sys.argv[0]] + [a for a in sys.argv[1:] if a != "--cli"]
        rosiecut.main()
    else:
        run_gui()


if __name__ == "__main__":
    main()
