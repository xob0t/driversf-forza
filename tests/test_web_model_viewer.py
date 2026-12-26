"""Exercise the viewer's wire format and read-only browser worker without a GPU or game."""

import shutil
import subprocess
import unittest

from dsfforza import REPO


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

    def test_worker_preserves_mounts_and_releases_proxy(self):
        self.run_module("""
import assert from "node:assert/strict";
import { File } from "node:buffer";
import { buildStoredZipBlob } from "./web/fs-bridge.js";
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
    return {
      toJs() { if (fail) throw Error("conversion failed"); return new Uint8Array([42]); },
      destroy() { destroyed++; }
    };
  },
};
const car = new File(["car!"], "car.sp");
const pkg = buildStoredZipBlob([{path:"car.sp", data:"car!"}]);
assert.deepEqual(await previewModel(runtime, {vanilla, car}), new Uint8Array([42]));
assert.deepEqual(await previewModel(runtime, {vanilla, car:pkg, packaged:true}), new Uint8Array([42]));
fail = true;
await assert.rejects(previewModel(runtime, {vanilla, car}), /conversion failed/);
assert.equal(mounted, null);
assert.equal(destroyed, 3);
await assert.rejects(previewModel(runtime, {vanilla, car:buildStoredZipBlob([]), packaged:true}), /No car.sp/);
assert.equal(mounted, null);
""")
