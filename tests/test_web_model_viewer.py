"""Exercise the viewer's wire format and read-only browser worker without a GPU or game."""

import json
import shutil
import subprocess
import unittest

from dsfforza import REPO
from dsfforza.game import car_render


@unittest.skipUnless(shutil.which("node"), "Node.js required for Web Builder module tests")
class TestWebModelViewer(unittest.TestCase):
    def run_module(self, source):
        result = subprocess.run(
            ["node", "--input-type=module", "-e", source],
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_projection_and_packet(self):
        self.run_module("""
import assert from "node:assert/strict";
import { camera, unpackModel } from "./web/model-renderer.js";
const bounds = [[-1.2, -0.3, -2.1], [1.2, 1.5, 2.6]];
const bytes = new Uint8Array(3 * 9 * 4 + 4);
const materials = [{first: 0, count: 3, texture: {width: 1, height: 1, offset: bytes.length - 4}}];
const header = new TextEncoder().encode(JSON.stringify({bounds, vertexCount: 3, materials}));
const len = Math.ceil(header.length / 4) * 4;
const data = new Uint8Array(4 + len + bytes.length).fill(32);
new DataView(data.buffer).setUint32(0, len, true);
data.set(header, 4);
data.set(bytes, 4 + len);
assert.equal(unpackModel(data).vertices.length, 108);
assert.throws(() => unpackModel(data.subarray(0, -1)), /texture/);
assert.throws(() => unpackModel(data.subarray(0, -9)), /geometry/);
const dot = (a,b) => a.reduce((s,x,i) => s + x*b[i], 0);
for (const aspect of [0.45, 1, 2.5]) {
  for (const yaw of [0, Math.PI/4, Math.PI/2, Math.PI]) {
    for (const pitch of [-Math.PI/2, 0, 0.3, Math.PI/2]) {
      const {centre, right, up, eye, distance, projection:p} = camera(bounds, aspect, {yaw, pitch, zoom:1});
      for (let i=0; i<8; i++) {
        const pt = centre.map((x,j) => bounds[(i >> j) & 1][j] - x);
        const z = distance - dot(eye, pt);
        assert(z > 0 && Math.abs(dot(right,pt)*p[0]) <= z && Math.abs(dot(up,pt)*p[1]) <= z);
        assert(Math.abs(p[2]*z+p[3]) <= z + 1e-9);
      }
    }
  }
}
""")

    def test_cockpit_projection_and_free_look(self):
        self.run_module("""
import assert from "node:assert/strict";
import { camera } from "./web/model-renderer.js";
import "./web/model-viewer.js";
const bounds = [[-1,-1,-2],[1,1,2]];
const near = 0.160428;
for (const x of [-0.35,0.35]) for (const aspect of [0.6,4/3,16/9,2.4]) {
  const driver = {position:[x,0.75,-0.2], hfov:70*Math.PI/180, near, far:3};
  const view = {yaw:-Math.PI,pitch:0,zoom:1};
  const cam = camera(bounds,aspect,view,driver);
  assert.deepEqual(cam.centre,driver.position);
  assert.equal(cam.distance,0);
  assert.equal(cam.right[0],-1);
  assert.equal(cam.eye[2],-1);
  const [fx,fy,a,b] = cam.projection;
  assert.ok(Math.abs(fx*Math.tan(driver.hfov/2)-1)<1e-10);
  assert.equal(fy,fx*aspect);
  assert.ok(Math.abs(a+b/near+1)<1e-10);
  assert.ok(a+b/2.2<1);
  const side = camera(bounds,aspect,{yaw:-Math.PI/2,pitch:0,zoom:2},driver);
  assert.deepEqual(side.centre,cam.centre);
  assert.equal(side.eye[0],-1);
  assert.equal(side.projection[0],2*fx);
}
""")

    def test_carbon_attributes_and_maps_are_scoped_to_the_draw(self):
        self.run_module("""
import assert from "node:assert/strict";
import { createRenderer, garageView, unpackModel } from "./web/model-renderer.js";
const vertexBytes = 12*36, end = vertexBytes + 6*12;
const map = offset => ({width:1,height:1,offset});
const trim = {mode:[0,0,0,1], tint:[0.1,0,0,-0.2], thread:[0,0.5,0,0.1], gloss:[0,0,0,5], reflection:0.15};
const materials = [false,true,false,true].map((carbon,i) => ({
  kind:"textured", first:3*i, count:3, colour:[1,1,1], shading:{},
  ...(carbon ? {trim, texture:map(end), weave:map(end+4)} : {}),
}));
const header = new TextEncoder().encode(JSON.stringify({bounds:[[-1,0,-2],[1,1,2]],vertexCount:12,materials}));
const bytes = new Uint8Array(4+header.length+end+8);
new DataView(bytes.buffer).setUint32(0,header.length,true);
bytes.set(header,4);
assert.equal(unpackModel(bytes).vertices.length,end);
assert.throws(()=>unpackModel(bytes.slice(0,-1)),/texture/);
assert.throws(()=>unpackModel(bytes.slice(0,-9)),/tangents/);
const names = ["carbon","textured","weaveMap","thread","gloss","mipBias","reflection"];
let unit=0, handles=0, enabled=false, pointer, program=0, active;
const units=[], draws=[], values={};
function set(name,v) { values[name]=v; }
const gl = new Proxy({
  TEXTURE0:0, TEXTURE1:1, NO_ERROR:0, getError:()=>0,
  createProgram:()=>++program, useProgram:p=>active=p,
  getInternalformatParameter:()=>[4], FRAMEBUFFER_COMPLETE:1, checkFramebufferStatus:()=>1,
  getShaderParameter:()=>true, getProgramParameter:()=>names.length,
  getActiveUniform:(_,i)=>({name:names[i]}), getUniformLocation:(_,name)=>name,
  uniform1i:set, uniform1f:set, uniform4fv:set,
  createTexture:()=>++handles, activeTexture:i=>unit=i, bindTexture:(_,t)=>units[unit]=t,
  enableVertexAttribArray(i) { if (i===4) enabled=true; },
  disableVertexAttribArray(i) { if (i===4) enabled=false; },
  vertexAttribPointer(i,size,type,norm,stride,offset) { if (i===4) pointer=offset; },
  drawArrays(_,first) {
    if (active===2) return; // display pass
    assert.equal(enabled,values.carbon);
    assert.equal(values.textured,false); // never multiply the base by selector RGB
    draws.push(enabled ? [units[0],units[values.weaveMap],pointer+12*first] : [units[0]]);
  },
}, {get:(o,k)=>o[k] ?? (()=>{})});
const renderer = createRenderer({width:900,height:480,getContext:()=>gl},bytes);
renderer.render({...garageView,zoom:1,pan:[0,0]});
assert.equal(handles,4); // studio buffer, white fallback, selector and weave shared between both draws
assert.deepEqual(draws,[[2],[3,4,vertexBytes],[2],[3,4,vertexBytes+36]]);
assert.deepEqual(values.thread,trim.thread);
assert.deepEqual(values.gloss,trim.gloss);
assert.equal(values.reflection,trim.reflection);
assert.equal(values.mipBias,trim.tint[3]);
""")

    def test_multi_base_and_emboss_state_are_scoped_and_validated(self):
        self.run_module("""
import assert from "node:assert/strict";
import { createRenderer, garageView, unpackModel } from "./web/model-renderer.js";
const vertexBytes = 9*36, end = vertexBytes + 3*16;
const map = offset => ({width:1,height:1,offset});
const emboss = {clip:0.5, normal_scale:2.0, gloss:[0.03,24,0.04,0.5], tint:[0.9,0.8,0.7,0]};
const materials = [
  {kind:"textured", first:0, count:3, colour:[1,1,1], shading:{}, texture:map(end), baseTextures:[map(end),map(end+4)]},
  {kind:"textured", first:3, count:3, colour:[1,1,1], shading:{}, texture:map(end), emboss, normalMap:map(end+8)},
  {kind:"textured", first:6, count:3, colour:[1,1,1], shading:{}, texture:map(end)},
];
const palette = [
  {swatch:[255,0,0], stripe:null, paint:{c2:[1,0,0],c3:[1,0,0],metallic:false,base_index:0}},
  {swatch:[0,255,0], stripe:null, paint:{c2:[0,1,0],c3:[0,1,0],metallic:false,base_index:1}},
  {swatch:[0,0,255], stripe:null, paint:{c2:[0,0,1],c3:[0,0,1],metallic:false,base_index:5}},
];
const header = new TextEncoder().encode(JSON.stringify({bounds:[[-1,0,-2],[1,1,2]],vertexCount:9,materials,palette}));
const bytes = new Uint8Array(4+header.length+end+12);
new DataView(bytes.buffer).setUint32(0,header.length,true);
bytes.set(header,4);
assert.equal(unpackModel(bytes).vertices.length,end);
assert.throws(()=>unpackModel(bytes.slice(0,-1)),/texture/);
assert.throws(()=>unpackModel(bytes.slice(0,-13)),/emboss tangents/);
const badHeader = new TextEncoder().encode(JSON.stringify({
  bounds:[[-1,0,-2],[1,1,2]],vertexCount:3,
  materials:[{kind:"textured",first:0,count:3,colour:[1,1,1],shading:{},normalMap:map(3*36+3*16)}],
}));
const badBytes = new Uint8Array(4+badHeader.length+3*36+3*16+4);
new DataView(badBytes.buffer).setUint32(0,badHeader.length,true);
badBytes.set(badHeader,4);
assert.throws(()=>unpackModel(badBytes),/emboss material/);

const names = ["emboss","embossNormal","normalScale","gloss","weaveMap"];
let unit=0, handles=0, enabled=false, pointer, attribSize, program=0, active;
const units=[], frames=[], values={};
function set(name,v) { values[name]=v; }
const gl = new Proxy({
  TEXTURE0:0, TEXTURE1:1, NO_ERROR:0, getError:()=>0,
  createProgram:()=>++program, useProgram:p=>active=p,
  getInternalformatParameter:()=>[4], FRAMEBUFFER_COMPLETE:1, checkFramebufferStatus:()=>1,
  getShaderParameter:()=>true, getProgramParameter:()=>names.length,
  getActiveUniform:(_,i)=>({name:names[i]}), getUniformLocation:(_,name)=>name,
  uniform1i:set, uniform1f:set, uniform4fv:set,
  createTexture:()=>++handles, activeTexture:i=>unit=i, bindTexture:(_,t)=>units[unit]=t,
  enableVertexAttribArray(i) { if (i===4) enabled=true; },
  disableVertexAttribArray(i) { if (i===4) enabled=false; },
  vertexAttribPointer(i,size,type,norm,stride,offset) { if (i===4) { attribSize=size; pointer=offset; } },
  drawArrays(_,first) {
    if (active===2) return;
    assert.equal(enabled, values.embossNormal);
    frames.at(-1).push({
      first, tex0:units[0], emboss:values.emboss, embossNormal:values.embossNormal,
      ...(enabled ? {tex1:units[values.weaveMap], size:attribSize, offset:pointer+16*first} : {}),
    });
  },
}, {get:(o,k)=>o[k] ?? (()=>{})});
const renderer = createRenderer({width:900,height:480,getContext:()=>gl},bytes);
for (const colour of [0, 1, 2, 0]) {
  frames.push([]);
  renderer.render({...garageView,zoom:1,pan:[0,0],colour});
}
assert.equal(handles,5); // studio buffer, white fallback, sheet0, sheet1, normalMap
// Multi-base draw switches tex0 from sheet0 (3) -> sheet1 (4) -> fail-closed sheet0 (3) -> sheet0 (3);
// emboss draw keeps sheet0 (3) and normalMap (5) with 4-float tangents; single-base draw stays on sheet0 (3).
assert.deepEqual(frames.map(f => f.map(d => d.tex0)), [[3,3,3],[4,3,3],[3,3,3],[3,3,3]]);
assert.deepEqual(frames[0][1], {first:3, tex0:3, emboss:true, embossNormal:true, tex1:5, size:4, offset:vertexBytes});
assert.equal(frames[0][2].emboss, false);
assert.equal(frames[0][2].embossNormal, false);
""")

    def test_garage_view_matches_picture_camera(self):
        bounds = [[-1.1, -0.2, -2.0], [1.0, 1.4, 2.5]]
        view = car_render._View(None, car_render.VANILLA_CAMERA, 900, 480, box=bounds)
        expected = {
            "bounds": bounds,
            "eye": view.eye.tolist(),
            "right": view.right.tolist(),
            "up": view.up.tolist(),
        }
        self.run_module(
            "const expected = "
            + json.dumps(expected)
            + """
import assert from "node:assert/strict";
import { camera, garageView } from "./web/model-renderer.js";
const dot = (a,b) => a.reduce((s,x,i) => s + x*b[i], 0);
const close = (a,b) => a.forEach((x,i) => assert(Math.abs(x-b[i]) < 1e-10));
for (const aspect of [0.45, 1, 2.5]) {
  const cam = camera(expected.bounds, aspect, {...garageView,zoom:1});
  close(cam.centre.map((x,i) => x + cam.eye[i]*cam.distance), expected.eye);
  close(cam.right,expected.right);
  close(cam.up,expected.up);
  for (let i=0; i<8; i++) {
    const p = cam.centre.map((x,j) => expected.bounds[(i >> j) & 1][j] - x);
    const z = cam.distance - dot(cam.eye,p);
    assert(Math.abs(dot(cam.right,p)*cam.projection[0]) <= z);
    assert(Math.abs(dot(cam.up,p)*cam.projection[1]) <= z);
  }
}
"""
        )

    def test_unlit_keeps_transparency_and_skips_reflections(self):
        self.run_module("""
import assert from "node:assert/strict";
import { createRenderer, garageView } from "./web/model-renderer.js";
const kinds = ["paint","trim_alpha","optics_mul","optics_refl","glass"];
const materials = kinds.map((kind,i) => ({kind,first:i*3,count:3,colour:[1,1,1],shading:{},optics:{}}));
const header = new TextEncoder().encode(JSON.stringify({
  bounds:[[-1,0,-2],[1,1,2]],vertexCount:15,materials,
  palette:[{swatch:[255,0,0],stripe:[0,0,0],paint:{metallic:true}},
           {swatch:[255,0,0],stripe:null,paint:{metallic:false}}],
}));
const bytes = new Uint8Array(4 + header.length + 15*36);
new DataView(bytes.buffer).setUint32(0,header.length,true);
bytes.set(header,4);
const frames = [];
let program=0, active;
// Record only the mode uniform and the draw order. Other GL calls are inert.
const gl = new Proxy({
  NO_ERROR:0, getError:()=>0, getShaderParameter:()=>true, getProgramParameter:()=>1,
  createProgram:()=>++program, useProgram:p=>active=p,
  getInternalformatParameter:()=>[4], FRAMEBUFFER_COMPLETE:1, checkFramebufferStatus:()=>1,
  getActiveUniform:()=>({name:"unlit"}), getUniformLocation:(_,name)=>name,
  uniform1i(name,value) { if (name==="unlit") frames.push([value]); },
  drawArrays(_,first) { frames.at(-1).push(active===2 ? "display" : kinds[first/3]); },
}, {get:(o,k) => o[k] ?? (()=>{})});
const renderer = createRenderer({width:900,height:480,getContext:()=>gl},bytes);
assert.deepEqual(renderer.swatches,[
  {rgb:[255,0,0],stripe:[0,0,0],metallic:true},
  {rgb:[255,0,0],stripe:null,metallic:false},
]);
for (const unlit of [false,true,false]) renderer.render({...garageView,zoom:1,pan:[0,0],unlit});
const lit = [false,...kinds,"glass","display"]; // RGB transmission, then additive reflection
assert.deepEqual(frames,[lit,[true,"paint","trim_alpha","optics_mul","glass"],lit]);

// A failed resolve allocation must not poison a retry or the Unlit canvas.
let bound, checks=0;
gl.bindFramebuffer=(_,fb)=>{ bound=fb; };
gl.createFramebuffer=()=>({});
gl.getInternalformatParameter=()=>null;
gl.checkFramebufferStatus=()=>++checks===2 ? 0 : 1;
const retry = createRenderer({width:900,height:480,getContext:()=>gl},bytes);
const view = {...garageView,zoom:1,pan:[0,0],unlit:false};
assert.throws(()=>retry.render(view), /studio buffers/);
assert.equal(bound,null);
retry.render({...view,unlit:true});
assert.equal(bound,null);
retry.render(view);
assert.equal(checks,4);
assert.equal(bound,null);
let released=false;
gl.getInternalformatParameter=()=>{ throw Error("init failed"); };
gl.isContextLost=()=>false;
gl.getExtension=name=>name==="WEBGL_lose_context" ? {loseContext(){released=true;}} : null;
assert.throws(()=>createRenderer({getContext:()=>gl},bytes), /init failed/);
assert.ok(released);
""")

    def test_switching_cockpit_rebinds_geometry_and_releases_both_scenes(self):
        self.run_module("""
import assert from "node:assert/strict";
import { createRenderer, garageView } from "./web/model-renderer.js";
const driverEye = {position:[0.3,0.6,0],yaw:Math.PI,pitch:0,hfov:1.2,near:0.16};
function pack(count,driverEye) {
  const header = new TextEncoder().encode(JSON.stringify({
    bounds:[[-1,-1,-2],[1,1,2]],vertexCount:count,driverEye,
    materials:[{kind:"trim",first:0,count,colour:[1,1,1],shading:{}}],
  }));
  const bytes = new Uint8Array(4+header.length+count*36);
  new DataView(bytes.buffer).setUint32(0,header.length,true);
  bytes.set(header,4);
  return bytes;
}
let buffer, next=0, centre, position;
const deleted=[],draws=[];
const gl = new Proxy({
  NO_ERROR:0, getError:()=>0, getShaderParameter:()=>true, getProgramParameter:()=>1,
  getActiveUniform:()=>({name:"centre"}), getUniformLocation:(_,name)=>name,
  createBuffer:()=>++next, bindBuffer:(_,b)=>buffer=b, deleteBuffer:b=>deleted.push(b),
  vertexAttribPointer:i=>{if(i===0) position=buffer;},
  uniform3fv:(name,v)=>{if(name==="centre") centre=v;},
  drawArrays:(_,first,count)=>draws.push([position,centre,count]),
}, {get:(o,k)=>o[k] ?? (()=>{})});
const renderer=createRenderer({width:800,height:450,getContext:()=>gl},pack(3));
const view={...garageView,zoom:1,pan:[0,0],unlit:true};
renderer.render(view);
assert.throws(()=>renderer.loadCockpit(pack(6)),/driver camera/);
assert.throws(()=>renderer.loadCockpit(pack(6,{...driverEye,near:8})),/clipping range/);
const cockpit=renderer.loadCockpit(pack(6,driverEye));
assert.ok(Math.abs(cockpit.driverEye.far - Math.hypot(1.3,1.6,2))<1e-10);
cockpit.render({...view,...cockpit.driverEye});
renderer.render(view);
assert.deepEqual(draws,[[1,[0,0,0],3],[2,driverEye.position,6],[1,[0,0,0],3]]);
renderer.dispose();
assert.deepEqual(deleted.sort(),[1,2]);
""")

    def test_shader_failure_releases_context(self):
        self.run_module("""
import assert from "node:assert/strict";
import { createRenderer } from "./web/model-renderer.js";
const header = new TextEncoder().encode(JSON.stringify({
  bounds: [[0,0,0],[1,1,1]], vertexCount: 3, materials: [{first: 0, count: 3}],
}));
const bytes = new Uint8Array(4 + header.length + 108);
new DataView(bytes.buffer).setUint32(0, header.length, true);
bytes.set(header, 4);
const freed = [];
const gl = {
  createProgram: () => "program", createShader: () => "shader",
  shaderSource() {}, compileShader() {}, getShaderParameter: () => false,
  getShaderInfoLog: () => "compile failure",
  deleteShader: x => freed.push(x), deleteProgram: x => freed.push(x),
  isContextLost: () => false, getExtension: name => ({loseContext: () => freed.push(name)}),
};
assert.throws(() => createRenderer({getContext: () => gl}, bytes), /compile failure/);
assert.deepEqual(freed, ["shader","program","WEBGL_lose_context"]);
assert.throws(() => createRenderer({getContext: () => null}, bytes), /WebGL 2/);
""")

    def test_even_light_uniforms_grade_and_retry(self):
        self.run_module("""
import assert from "node:assert/strict";
import { createRenderer, garageView } from "./web/model-renderer.js";
const kinds = ["paint","trim_alpha","optics_mul","optics_refl","glass"];
const materials = kinds.map((kind,i) => ({kind,first:i*3,count:3,colour:[1,1,1],shading:{},optics:{}}));
const header = new TextEncoder().encode(JSON.stringify({
  bounds:[[-1,0,-2],[1,1,2]],vertexCount:15,materials,
}));
const bytes = new Uint8Array(4 + header.length + 15*36);
new DataView(bytes.buffer).setUint32(0,header.length,true);
bytes.set(header,4);
const names = ["unlit","even"];
const frames = [];
let program=0, active, frame;
const gl = new Proxy({
  NO_ERROR:0, getError:()=>0, getShaderParameter:()=>true,
  getProgramParameter:()=>names.length,
  createProgram:()=>++program, useProgram:p=>active=p,
  getInternalformatParameter:()=>[4], FRAMEBUFFER_COMPLETE:1, checkFramebufferStatus:()=>1,
  getActiveUniform:(_,i)=>({name:names[i]}), getUniformLocation:(_,name)=>name,
  uniform1i(name,value) {
    if (name==="unlit") { frame = {unlit:value, even:null, neutral:null, draws:[]}; frames.push(frame); }
    else if (name==="even") frame.even = value;
    else if (name==="neutral") frame.neutral = value;
  },
  drawArrays(_,first) { frame.draws.push(active===2 ? "display" : kinds[first/3]); },
}, {get:(o,k) => o[k] ?? (()=>{})});
const renderer = createRenderer({width:900,height:480,getContext:()=>gl},bytes);
const base = {...garageView,zoom:1,pan:[0,0]};
renderer.render(base);
renderer.render({...base,even:true});
renderer.render({...base,even:true,unlit:true});
renderer.render({...base,even:false,unlit:false});
const litDraws = [...kinds,"glass","display"];
assert.deepEqual(frames, [
  {unlit:false, even:false, neutral:false, draws:litDraws},
  {unlit:false, even:true,  neutral:true,  draws:litDraws},
  {unlit:true,  even:false, neutral:null,  draws:["paint","trim_alpha","optics_mul","glass"]},
  {unlit:false, even:false, neutral:false, draws:litDraws},
]);

// Even light shares studioTarget; a failed allocation must recover on retry.
let bound, checks=0;
gl.bindFramebuffer=(_,fb)=>{ bound=fb; };
gl.createFramebuffer=()=>({});
gl.getInternalformatParameter=()=>null;
gl.checkFramebufferStatus=()=>++checks===2 ? 0 : 1;
const retry = createRenderer({width:900,height:480,getContext:()=>gl},bytes);
assert.throws(()=>retry.render({...base,even:true}), /studio buffers/);
assert.equal(bound,null);
retry.render({...base,even:true});
assert.equal(checks,4);
assert.equal(bound,null);
assert.equal(frames.at(-1).even, true);
assert.equal(frames.at(-1).neutral, true);
""")

    def test_even_light_controls_and_shortcuts(self):
        html = (REPO / "web" / "index.html").read_text(encoding="utf-8")
        dialog = html.split('<dialog id="model-viewer"', 1)[1].split("</dialog>", 1)[0]
        self.assertIn('data-camera="even"', dialog)
        self.assertIn('aria-keyshortcuts="E"', dialog)
        self.assertIn('data-camera="unlit"', dialog)
        self.run_module("""
import assert from "node:assert/strict";
import { openModel } from "./web/model-viewer.js";
const header = new TextEncoder().encode(JSON.stringify({
  bounds:[[-1,0,-2],[1,1,2]],vertexCount:3,
  materials:[{kind:"paint",first:0,count:3,colour:[1,1,1],shading:{}}],
}));
const bytes = new Uint8Array(4 + header.length + 3*36);
new DataView(bytes.buffer).setUint32(0,header.length,true);
bytes.set(header,4);
const names = ["unlit","even","wire"];
const renders = [];
let current, program=0, disposed=false;
const gl = new Proxy({
  NO_ERROR:0, getError:()=>0, getShaderParameter:()=>true,
  getProgramParameter:()=>names.length,
  createProgram:()=>++program, useProgram:()=>{},
  getInternalformatParameter:()=>[4], FRAMEBUFFER_COMPLETE:1, checkFramebufferStatus:()=>1,
  getActiveUniform:(_,i)=>({name:names[i]}), getUniformLocation:(_,name)=>name,
  isContextLost:()=>false,
  getExtension:name=>name==="WEBGL_lose_context" ? {loseContext(){disposed=true;}} : null,
  uniform1i(name,value) {
    if (name==="wire") { current = {wire:value, unlit:null, even:null, neutral:null}; renders.push(current); }
    else if (current && (name==="unlit" || name==="even" || name==="neutral")) current[name] = value;
  },
}, {get:(o,k)=>o[k] ?? (()=>{})});

function makeEl(tag, attrs = {}) {
  const listeners = new Map(), attributes = new Map(Object.entries(attrs));
  const el = {
    tag, hidden:false, textContent:"", open:false, dataset:{},
    clientWidth:800, clientHeight:450, width:800, height:450, children:[],
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { this.children = [...nodes]; },
    remove() {}, focus() {},
    setAttribute(k,v) { attributes.set(k,String(v)); },
    getAttribute(k) { return attributes.get(k); },
    getContext() { return gl; },
    addEventListener(type, fn, opts = {}) {
      const list = listeners.get(type) ?? [];
      list.push({fn, once:Boolean(opts.once)});
      listeners.set(type, list);
      opts.signal?.addEventListener("abort", () => {
        listeners.set(type, (listeners.get(type) ?? []).filter(entry => entry.fn !== fn));
      }, {once:true});
    },
    dispatch(type, event = {}) {
      const list = [...(listeners.get(type) ?? [])];
      for (const entry of list) {
        if (entry.once) listeners.set(type, (listeners.get(type) ?? []).filter(e => e !== entry));
        entry.fn(event);
      }
    },
  };
  return el;
}

const buttons = {};
for (const name of ["front","side","rear","top","cockpit","even","unlit","wire","out","in","reset"]) {
  const b = makeEl("button", {"aria-pressed":"false"});
  b.dataset.camera = name;
  buttons[name] = b;
}
const dialog = makeEl("dialog");
const stage = makeEl("div"), status = makeEl("p"), toolbar = makeEl("div");
const stats = makeEl("span"), title = makeEl("h2"), help = makeEl("p");
const colours = makeEl("section"), swatches = makeEl("div");
help.textContent = "orbit help";
colours.querySelector = s => s === ".model-swatches" ? swatches : null;
dialog.showModal = () => { dialog.open = true; };
dialog.querySelector = s => ({
  ".model-stage":stage, "[role=status]":status, ".model-toolbar":toolbar,
  ".model-stats":stats, "h2":title, "#model-help":help, ".model-colours":colours,
  "[data-camera=cockpit]":buttons.cockpit, "[data-camera=even]":buttons.even,
  "[data-camera=unlit]":buttons.unlit, "[data-camera=wire]":buttons.wire,
})[s] ?? null;
dialog.querySelectorAll = s => s === "[data-camera]" ? Object.values(buttons) : [];

const queue = [];
globalThis.document = { getElementById:id => id === "model-viewer" ? dialog : null, createElement:t => makeEl(t) };
globalThis.window = { devicePixelRatio: 1 };
globalThis.ResizeObserver = class { observe() {} disconnect() {} };
globalThis.requestAnimationFrame = fn => { queue.push(fn); return queue.length; };
globalThis.cancelAnimationFrame = () => { queue.length = 0; };
const flush = () => { while (queue.length) queue.shift()(); };

await openModel("Test car", async () => ({bytes}));
flush();
const canvas = stage.children[0];
assert.equal(buttons.even.getAttribute("aria-pressed"), "false");
assert.equal(buttons.unlit.getAttribute("aria-pressed"), "false");
assert.deepEqual(renders.at(-1), {wire:false, unlit:false, even:false, neutral:false});

buttons.even.dispatch("click");
flush();
assert.equal(buttons.even.getAttribute("aria-pressed"), "true");
assert.equal(buttons.unlit.getAttribute("aria-pressed"), "false");
assert.deepEqual(renders.at(-1), {wire:false, unlit:false, even:true, neutral:true});

buttons.wire.dispatch("click");
flush();
assert.equal(buttons.even.getAttribute("aria-pressed"), "true");
assert.equal(buttons.wire.getAttribute("aria-pressed"), "true");
assert.deepEqual(renders.at(-1), {wire:true, unlit:false, even:true, neutral:true});

buttons.unlit.dispatch("click");
flush();
assert.equal(buttons.even.getAttribute("aria-pressed"), "false");
assert.equal(buttons.unlit.getAttribute("aria-pressed"), "true");
assert.equal(buttons.wire.getAttribute("aria-pressed"), "true");
assert.deepEqual(renders.at(-1), {wire:true, unlit:true, even:false, neutral:null});

let prevented = 0;
const key = (k, extra = {}) => ({key:k, repeat:false, preventDefault(){prevented++;}, ...extra});
canvas.dispatch("keydown", key("e"));
flush();
assert.equal(buttons.even.getAttribute("aria-pressed"), "true");
assert.equal(buttons.unlit.getAttribute("aria-pressed"), "false");
assert.deepEqual(renders.at(-1), {wire:true, unlit:false, even:true, neutral:true});

// Repeat keydown must not flicker the toggle.
canvas.dispatch("keydown", key("e", {repeat:true}));
flush();
assert.equal(buttons.even.getAttribute("aria-pressed"), "true");

// Pressing E again returns to default Studio lighting.
canvas.dispatch("keydown", key("E"));
flush();
assert.equal(buttons.even.getAttribute("aria-pressed"), "false");
assert.equal(buttons.unlit.getAttribute("aria-pressed"), "false");
assert.deepEqual(renders.at(-1), {wire:true, unlit:false, even:false, neutral:false});

canvas.dispatch("keydown", key("u"));
flush();
assert.equal(buttons.unlit.getAttribute("aria-pressed"), "true");
assert.equal(buttons.even.getAttribute("aria-pressed"), "false");
assert.equal(prevented, 4);

dialog.open = false;
dialog.dispatch("close");
assert.ok(disposed);
""")

    def test_worker_preserves_mounts_and_releases_proxy(self):
        self.run_module("""
import assert from "node:assert/strict";
import { File } from "node:buffer";
import { buildStoredZipBlob, carTitle, packageCarTitle } from "./web/fs-bridge.js";
import { previewModel } from "./web/worker.js";
globalThis.File = File;
let mounted = null, destroyed = 0, fail = false;
const vanilla = new File(["vanilla"], "DNGVEHICLES.SP");
vanilla.arrayBuffer = () => { throw Error("Whole archive read"); };
const runtime = {
  FS: {
    filesystems: {WORKERFS:{}},
    mkdirTree(p) { assert.equal(p, "/preview"); },
    mount(type, { files }, p) {
      assert.equal(p,"/preview");
      assert.equal(mounted,null);
      assert.equal(type,this.filesystems.WORKERFS);
      assert.deepEqual(files.map(f => f.name), ["dngvehicles.sp","car.sp"]);
      assert.equal(files[1].size, 4);
      mounted = p;
    },
    unmount(p) { assert.equal(p,mounted); mounted=null; }
  },
  runPython(source) {
    assert.match(source, /model_preview.pack/);
    assert.ok(source.includes(destroyed === 3 ? "cockpit=True" : "cockpit=False"));
    return {
      toJs() { if (fail) throw Error("conversion failed"); return new Uint8Array([42]); },
      destroy() { destroyed++; }
    };
  },
};
const car = new File(["car!"], "car.sp");
const pkg = buildStoredZipBlob([{path:"car.sp", data:"car!"}]);
const packet = {bytes:new Uint8Array([42]), title:null};
assert.deepEqual(await previewModel(runtime, {vanilla, car}), packet);
assert.deepEqual(await previewModel(runtime, {vanilla, car:pkg, packaged:true}), packet);
const names = {make:"FERRARI", model:"#83 RISI COMPETIZIONE F430GT", year:2010, display:"Ferrari 83 F430GT (2010)"};
const title = "FERRARI #83 RISI COMPETIZIONE F430GT (2010)";
assert.equal(carTitle(names), title);
assert.equal(carTitle({...names, year:null}), "FERRARI #83 RISI COMPETIZIONE F430GT");
assert.equal(carTitle({...names, make:"UNKNOWN"}), names.display);
assert.equal(carTitle({media:"raw"}), "raw");
const named = buildStoredZipBlob([{path:"car.sp", data:"car!"}, {path:"car.json", data:JSON.stringify({names})}]);
assert.deepEqual(await previewModel(runtime, {vanilla, car:named, packaged:true}), {...packet, title});
assert.deepEqual(await previewModel(runtime, {vanilla,car:named,packaged:true,cockpit:true}), {...packet,title});
const broken = buildStoredZipBlob([{path:"car.json", data:"{"}]);
assert.equal(packageCarTitle(await broken.arrayBuffer()), null);
const blank = buildStoredZipBlob([{path:"car.json",data:JSON.stringify({names:{display:""}})}]);
assert.equal(packageCarTitle(await blank.arrayBuffer()), null);
fail = true;
await assert.rejects(previewModel(runtime, {vanilla, car}), /conversion failed/);
assert.equal(mounted, null);
assert.equal(destroyed, 5);
await assert.rejects(previewModel(runtime, {vanilla, car:buildStoredZipBlob([]), packaged:true}), /No car.sp/);
assert.equal(mounted, null);
""")
