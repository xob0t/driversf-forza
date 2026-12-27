// WebGL 2 studio preview of the player's packaged DSF exterior. Packet layout
// and material fields come from dsfforza.game.model_preview.pack.
export function unpackModel(bytes) {
  const length = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength).getUint32(0, true);
  const start = 4 + length;
  const { bounds, vertexCount, materials, palette = [] } = JSON.parse(new TextDecoder().decode(bytes.subarray(4, start)));
  const payload = bytes.subarray(start);
  const vertexBytes = vertexCount * 9 * 4;
  if (!vertexCount || vertexBytes > payload.length || !bounds.flat().every(Number.isFinite)) {
    throw new Error("The model has no usable geometry.");
  }
  for (const { first, count, texture } of materials) {
    if (first < 0 || count <= 0 || (first + count) > vertexCount || count % 3) {
      throw new Error("Incomplete model triangles.");
    }
    if (texture && (texture.offset < vertexBytes ||
        texture.offset + texture.width * texture.height * 4 > payload.length)) {
      throw new Error("Incomplete model texture.");
    }
  }
  return { bounds, vertexCount, materials, palette, vertices: payload.subarray(0, vertexBytes), payload };
}

// gui_assets.render_car uses car_render.VANILLA_CAMERA. _View measures
// positive yaw towards -X (the car's right), opposite our orbit control.
export const garageView = {
  yaw: -36.5 * Math.PI / 180, pitch: 13 * Math.PI / 180, lengths: 1.3,
};

// DSF coordinates are +Y up, +Z forward. Fit every corner of the bounding
// box to the perspective frustum, reserving a small margin for the viewer UI.
export function camera([lo, hi], aspect, { yaw, pitch, zoom, lengths }) {
  const centre = hi.map((x, i) => (x + lo[i]) / 2);
  const half = hi.map((x, i) => (x - lo[i]) / 2);
  const radius = Math.hypot(...half);
  if (!(radius > 0)) throw new Error("Empty model bounds.");
  const c = Math.cos(yaw), s = Math.sin(yaw), h = Math.cos(pitch), v = Math.sin(pitch);
  const eye = [s * h, v, c * h], right = [c, 0, -s], up = [-s * v, h, -c * v];
  // Keep the garage eye fixed across aspect ratios. Change only the
  // framing. The individual inspection presets retain their 30 degree FOV.
  const fixedDistance = lengths != null;
  let distance = fixedDistance ? lengths * 2 * Math.max(...half) : 0;
  let focal = fixedDistance ? Infinity : 1 / Math.tan(15 * Math.PI / 180);
  const dot = (a, b) => a[0]*b[0] + a[1]*b[1] + a[2]*b[2];
  for (let i = 0; i < 8; i++) {
    const p = half.map((x, j) => i & (1 << j) ? x : -x);
    const span = Math.max(Math.abs(dot(right, p)) / aspect, Math.abs(dot(up, p)));
    if (fixedDistance) {
      if (span > 0) focal = Math.min(focal, (distance - dot(eye, p)) * 0.90 / span);
    } else {
      distance = Math.max(distance, dot(eye, p) + span * focal / 0.90);
    }
  }
  const near = Math.max(radius / 100, distance - radius), far = distance + radius;
  return { centre, eye, right, up, distance, projection: [
    focal * zoom / aspect, focal * zoom, (far + near) / (far - near), -2 * near * far / (far - near),
  ] };
}

const VERTEX = `#version 300 es
layout(location=0) in vec3 position;
layout(location=1) in vec3 normal;
layout(location=2) in vec2 uv;
layout(location=3) in float sky;
uniform vec3 centre, right, up, eye;
uniform float distanceToCar;
uniform vec4 projection;
uniform vec2 pan;
out vec3 N, ray, bary;
out vec2 texcoord;
out float ao;
void main() {
  vec3 p = position - centre;
  ray = p - distanceToCar * eye;
  float depth = -dot(eye, ray);
  vec2 xy = vec2(dot(right,p), dot(up,p)) * projection.xy + pan * depth;
  gl_Position = vec4(xy, projection.z * depth + projection.w, depth);
  N = normal;
  texcoord = uv;
  ao = sky;
  bary = vec3(0);
  bary[gl_VertexID % 3] = 1.0;
}`;

// car_render.py: Paint.at, _studio_base, _shade_studio, _environment,
// _light and display(GARAGE_STUDIO). This is the garage lighting rig.
// Animated lamps, carbon fibres and game post-processing are not simulated.
const FRAGMENT = `#version 300 es
precision highp float;
in vec3 N, ray, bary;
in vec2 texcoord;
in float ao;
uniform sampler2D atlas;
uniform vec3 right, eye, colour, tint2, tint3, inkTint;
uniform vec4 response; // diffuse, f0, reflection, gloss
uniform vec2 specular, pigment, decalScale;
uniform bool textured, chassis, packedMap, chrome, decal, blendPaint, glass, wire;
uniform bool trimAlpha, tintByAlpha, unlit;
uniform int lens;
uniform vec3 lensScale, lensBias;
uniform vec4 lensFresnel;
uniform vec2 lensStrength;
uniform float clipAlpha;
out vec4 pixel;

vec3 linearRGB(vec3 s) {
  return mix(pow((s+0.055)/1.055,vec3(2.4)),s/12.92,lessThanEqual(s,vec3(0.04045)));
}
vec3 srgb(vec3 x) {
  return mix(1.055*pow(x,vec3(1.0/2.4))-0.055,12.92*x,lessThanEqual(x,vec3(0.0031308)));
}
vec3 display(vec3 rgb) {
  return srgb(pow(clamp(rgb * vec3(1.3175,1,0.68),0.0,1.0),vec3(1.25)));
}
// NumPy evaluates the constant term x**0 as 1 even at x=0. GLSL
// leaves pow(0,0) undefined for materials with a zero exponent.
float materialPower(float x, float exponent) {
  return exponent == 0.0 ? 1.0 : pow(x,exponent);
}
vec3 environment(vec3 d) {
  vec3 floorLight = mix(vec3(0.015,0.015,0.016),vec3(0.06,0.06,0.065),clamp(1.0+4.0*d.y,0.0,1.0));
  vec3 sky = mix(vec3(0.04,0.0425,0.0475),vec3(0.25),sqrt(max(0.0,d.y)));
  float box = smoothstep(0.86,0.95,dot(d,normalize(vec3(0.45,0.75,-0.5))));
  return 2.0 * (mix(floorLight,sky,smoothstep(-0.02,0.06,d.y)) + 0.45*box);
}
void main() {
  vec4 t = texture(atlas,texcoord);
  if (textured && t.a < clipAlpha) discard;
  vec3 n = normalize(N), r = normalize(ray);
  if (dot(n,r)>0.0) n = -n;
  float grazing = clamp(1.0+dot(n,r),0.0,1.0);
  // Unlit inspection uses the same fixed pigment as the palette swatch.
  vec3 paint = unlit ? tint2 : mix(tint2,tint3,mix(pigment.y,1.0,materialPower(grazing,pigment.x)));
  vec3 base = colour;
  if (chassis) base = paint;
  if (textured) {
    vec3 texel = linearRGB(t.rgb);
    if (decal) {
      vec3 ink = texel * decalScale.x * mix(inkTint,vec3(1),t.a);
      base = blendPaint ? mix(paint * decalScale.y, ink, t.a) : ink;
    } else if (chassis) base = texel.rrr * mix(vec3(1),paint,t.b);
    else if (packedMap) base = texel.rrr;
    else if (!chrome) base = colour * texel * (tintByAlpha ? t.a : 1.0);
  }
  vec3 key = normalize(-0.5*right + vec3(0,0.55,0) + 0.55*eye);
  float occ = clamp(ao,0.0,1.0), direct = 1.0 + 0.66*(occ-1.0);
  float f = unlit ? response.y : mix(response.y,1.0,pow(grazing,5.0));
  float spec = 1.6562 * specular.x * materialPower(max(dot(n,normalize(key-r)),0.0),specular.y);
  vec3 diffuse = base * (0.4*(1.0+n.y)*0.5*occ + 1.15*max(dot(n,key),0.0)*direct);
  vec3 env = environment(normalize(mix(n,reflect(r,n),response.w)));
  float refl = f * response.z;
  vec3 light = diffuse*response.x*(1.0-refl) + (env*refl + spec)*direct;
  if (chrome) light = packedMap && textured ? diffuse+(env+spec)*t.g*direct
                                           : diffuse*response.x + env*base*refl*occ + spec*direct;
  // Approximate transmitted RGB with the green component of GLASS_TINT
  // for source-over blending on the browser's default framebuffer.
  float alpha = glass ? 1.0 - (1.0-f)*0.6 : 1.0;
  if (trimAlpha) alpha = t.a;
  // The glass reflection is additive. Dividing by alpha here would
  // clip highlights before blending on the fixed-point canvas.
  vec3 rgb;
  if (unlit) {
    // Show the decoded linear base in sRGB, without the studio grade,
    // light, AO or highlights. Glass still transmits at face-on opacity.
    rgb = glass ? vec3(0) : srgb(clamp(base,0.0,1.0));
  } else {
    rgb = glass ? display(env*refl+spec) : display(light);
  }
  // FORZA_LensMultiply and LensReflect use the existing colour buffer.
  // See car_render._shade_optics_mul and _shade_optics_refl.
  if (lens == 1) {
    vec3 filterRGB = clamp(linearRGB(t.rgb)*lensScale + lensBias,0.0,1.0);
    // DST_COLOR already includes the studio tint. Approximate the ratio
    // display(dst*filter)/display(dst) using the garage and sRGB powers.
    rgb = pow(filterRGB,vec3((unlit ? 1.0 : 1.25)/2.4));
  }
  if (lens == 2) {
    float power = materialPower(1.0-grazing,lensFresnel.y);
    float weight = lensFresnel.x*power + lensFresnel.z;
    vec3 term = clamp(environment(reflect(r,n)),0.0,1.0)*max(mix(lensStrength.y,lensStrength.x,weight),0.0);
    rgb = display(term*term*clamp(occ*1.6,0.0,1.0));
  }
  if (wire) {
    vec3 edge = smoothstep(vec3(0),fwidth(bary),bary);
    rgb = mix(vec3(1,0.72,0.19),rgb*0.45,min(edge.x,min(edge.y,edge.z)));
  }
  pixel = vec4(trimAlpha ? rgb*alpha : rgb,alpha);
}`;

function compile(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const message = gl.getShaderInfoLog(shader);
    gl.deleteShader(shader);
    throw new Error(message);
  }
  return shader;
}

function releaseContext(gl) {
  // Each opening owns its canvas. Retire the context before a later
  // opening can hit the browser's per-page WebGL context limit.
  if (!gl.isContextLost()) gl.getExtension("WEBGL_lose_context")?.loseContext();
}

function programFor(gl) {
  const program = gl.createProgram();
  try {
    for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]]) {
      const shader = compile(gl, type, source);
      gl.attachShader(program, shader);
      gl.deleteShader(shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(program));
    gl.useProgram(program);
    return program;
  } catch (error) {
    gl.deleteProgram(program);
    releaseContext(gl);
    throw error;
  }
}

export function createRenderer(canvas, bytes) {
  const model = unpackModel(bytes);
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: true });
  if (!gl) throw new Error("Enable WebGL 2 in your browser to view this model.");
  const program = programFor(gl);
  const buffer = gl.createBuffer();
  const textures = new Map();
  const uniforms = {};
  for (let i = 0; i < gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS); i++) {
    const { name } = gl.getActiveUniform(program, i);
    uniforms[name] = gl.getUniformLocation(program, name);
  }
  function dispose() {
    gl.useProgram(null);
    for (const texture of textures.values()) gl.deleteTexture(texture);
    gl.deleteBuffer(buffer);
    gl.deleteProgram(program);
    releaseContext(gl);
  }
  const { bounds, vertexCount, materials, palette } = model;
  try {
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, model.vertices, gl.STATIC_DRAW);
    for (const [index, size, offset] of [[0,3,0],[1,3,3],[2,2,6],[3,1,8]]) {
      gl.enableVertexAttribArray(index);
      gl.vertexAttribPointer(index, size, gl.FLOAT, false, 36, offset * 4);
    }
    // A complete white texture also keeps untextured draws valid in WebGL.
    for (const { texture } of [{ texture: null }, ...materials]) {
      const key = texture?.offset;
      if (textures.has(key)) continue;
      const { width, height } = texture || { width: 1, height: 1 };
      const pixels = texture ? model.payload.subarray(key, key + width * height * 4)
                             : new Uint8Array([255,255,255,255]);
      const handle = gl.createTexture();
      textures.set(key, handle);
      gl.bindTexture(gl.TEXTURE_2D, handle);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      gl.generateMipmap(gl.TEXTURE_2D);
    }
    if (gl.getError() !== gl.NO_ERROR) throw new Error("The graphics device could not load this model.");
  } catch (error) {
    dispose();
    throw error;
  }
  // Same order as car_render._OPTICS_RANK. Glass is drawn last.
  const rank = { trim_alpha: 0, optics_mul: 1, optics_refl: 2, optics_glass: 3, optics_cover: 3, lens: 3, glass: 4 };
  const opaque = materials.filter(m => !Object.hasOwn(rank, m.kind));
  const transparent = materials.filter(m => Object.hasOwn(rank, m.kind)).sort((a,b) => rank[a.kind] - rank[b.kind]);
  const u = uniforms;
  function draw(m, entry) {
    const { texture, trim, decal, optics } = m;
    // Only the body and paint-linked decals reference the car palette.
    // A decal with its own clear coat retains that material response.
    const paint = m.paint && entry ? entry.paint : m.paint;
    const sh = m.paletteShading && entry ? entry.shading : m.shading;
    gl.bindTexture(gl.TEXTURE_2D, textures.get(texture?.offset));
    gl.uniform1i(u.textured, Boolean(texture && (!trim || trim.mode[0])));
    gl.uniform1i(u.chassis, m.kind === "paint" || m.kind === "metallic");
    gl.uniform1i(u.packedMap, m.packed);
    gl.uniform1i(u.chrome, m.kind === "chrome");
    gl.uniform1i(u.glass, rank[m.kind] >= 3);
    gl.uniform1i(u.trimAlpha, m.kind === "trim_alpha");
    gl.uniform1i(u.tintByAlpha, Boolean(trim?.mode[1]));
    gl.uniform1i(u.lens, m.kind === "optics_mul" ? 1 : m.kind === "optics_refl" ? 2 : 0);
    if (m.kind === "optics_mul") {
      gl.uniform3fv(u.lensScale, optics.scale);
      gl.uniform3fv(u.lensBias, optics.bias);
    } else if (m.kind === "optics_refl") {
      gl.uniform4f(u.lensFresnel, optics.fresnel_scale, optics.fresnel_power, optics.fresnel_bias_a, 0);
      gl.uniform2f(u.lensStrength, optics.direct, optics.glancing);
    }
    gl.uniform1i(u.decal, Boolean(decal));
    gl.uniform1i(u.blendPaint, Boolean(decal?.paint_blend));
    gl.uniform1f(u.clipAlpha, m.alphaTest ? 0.5 : trim?.clip ?? -1);
    // _base uses ordinary textures directly. Only _shade_trim multiplies
    // by the trim tint. Chrome keeps its base even with a texture bound.
    const colour = texture && m.kind !== "chrome" ? [1,1,1] : m.colour;
    gl.uniform3fv(u.colour, trim ? trim.tint.slice(0,3) : colour);
    gl.uniform3fv(u.tint2, paint?.c2 ?? m.colour);
    gl.uniform3fv(u.tint3, paint?.c3 ?? m.colour);
    gl.uniform2f(u.pigment, paint?.power ?? 1, paint?.bias ?? 0);
    gl.uniform3fv(u.inkTint, decal?.ink_tint ?? [1,1,1]);
    gl.uniform2f(u.decalScale, decal?.scale ?? 1, decal?.paint_scale ?? 1);
    gl.uniform4f(u.response, sh.diffuse, sh.f0, sh.reflect, sh.gloss);
    gl.uniform2f(u.specular, sh.highlight, sh.power);
    gl.drawArrays(gl.TRIANGLES, m.first, m.count);
  }
  function render(view) {
    const { width, height } = canvas;
    const cam = camera(bounds, width / height, view);
    gl.viewport(0, 0, width, height);
    gl.enable(gl.DEPTH_TEST);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    for (const name of ["centre", "right", "up", "eye"]) gl.uniform3fv(u[name], cam[name]);
    gl.uniform1f(u.distanceToCar, cam.distance);
    gl.uniform4fv(u.projection, cam.projection);
    gl.uniform2fv(u.pan, view.pan);
    gl.uniform1i(u.wire, view.wire);
    gl.uniform1i(u.unlit, view.unlit);
    const entry = palette[view.colour];
    for (const m of opaque) draw(m, entry);
    gl.enable(gl.BLEND);
    gl.depthMask(false);
    for (const m of transparent) {
      if (view.unlit && m.kind === "optics_refl") continue;
      if (m.kind === "optics_mul") gl.blendFuncSeparate(gl.DST_COLOR, gl.ZERO, gl.ZERO, gl.ONE);
      else if (m.kind === "optics_refl") gl.blendFuncSeparate(gl.ONE, gl.ONE, gl.ZERO, gl.ONE);
      else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      draw(m, entry);
    }
    gl.depthMask(true);
    gl.disable(gl.BLEND);
  }
  const swatches = palette.map(({ swatch, stripe, paint }) => ({ rgb: swatch, stripe, metallic: paint.metallic }));
  return { render, dispose, triangles: vertexCount / 3, swatches };
}
