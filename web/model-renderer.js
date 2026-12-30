// WebGL 2 studio preview of the player's packaged DSF model. Packet layout
// and material fields come from dsfforza.game.model_preview.pack.
export function unpackModel(bytes) {
  const length = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength).getUint32(0, true);
  const start = 4 + length;
  const { bounds, vertexCount, materials, palette = [], driverEye } = JSON.parse(new TextDecoder().decode(bytes.subarray(4, start)));
  const payload = bytes.subarray(start);
  let vertexBytes = vertexCount * 9 * 4;
  if (!vertexCount || vertexBytes > payload.length || !bounds.flat().every(Number.isFinite)) {
    throw new Error("The model has no usable geometry.");
  }
  for (const draw of materials) {
    const { first, count, texture, weave, trim } = draw;
    if (first < 0 || count <= 0 || (first + count) > vertexCount || count % 3) {
      throw new Error("Incomplete model triangles.");
    }
    if (weave) {
      if (!texture || !trim?.mode[3]) throw new Error("Incomplete carbon material.");
      draw.fibreOffset = vertexBytes;
      vertexBytes += count * 3 * 4;
      if (vertexBytes > payload.length) throw new Error("Incomplete carbon tangents.");
    }
  }
  for (const draw of materials) {
    if (draw.normalMap) {
      if (!draw.emboss) throw new Error("Incomplete emboss material.");
      draw.tangentOffset = vertexBytes;
      vertexBytes += draw.count * 4 * 4;
      if (vertexBytes > payload.length) throw new Error("Incomplete emboss tangents.");
    }
  }
  for (const { texture, weave, normalMap, baseTextures } of materials) {
    for (const map of [texture, weave, normalMap, ...(baseTextures ?? [])]) {
      if (map && (map.offset < vertexBytes || map.offset + map.width * map.height * 4 > payload.length)) {
        throw new Error("Incomplete model texture.");
      }
    }
  }
  if (driverEye) {
    // Reject a corrupt FOV before allocating buffers or switching views.
    // No look direction can see past the most distant corner of the box.
    const far = Math.hypot(...driverEye.position.map((x, i) =>
      Math.max(Math.abs(bounds[0][i] - x), Math.abs(bounds[1][i] - x))));
    if (!(driverEye.near > 0 && far > driverEye.near)) throw new Error("Invalid cockpit clipping range.");
    driverEye.far = far;
  }
  return { bounds, vertexCount, materials, palette, driverEye, vertices: payload.subarray(0, vertexBytes), payload };
}

// gui_assets.render_car uses car_render.VANILLA_CAMERA. _View measures
// positive yaw towards -X (the car's right), opposite our orbit control.
export const garageView = {
  yaw: -36.5 * Math.PI / 180, pitch: 13 * Math.PI / 180, lengths: 1.3,
};

// DSF coordinates are +Y up, +Z forward. Fit every corner of the bounding
// box to the perspective frustum, reserving a small margin for the viewer UI.
export function camera([lo, hi], aspect, { yaw, pitch, zoom, lengths }, driverEye) {
  const centre = hi.map((x, i) => (x + lo[i]) / 2);
  const half = hi.map((x, i) => (x - lo[i]) / 2);
  const radius = Math.hypot(...half);
  if (!(radius > 0)) throw new Error("Empty model bounds.");
  const c = Math.cos(yaw), s = Math.sin(yaw), h = Math.cos(pitch), v = Math.sin(pitch);
  const eye = [s * h, v, c * h], right = [c, 0, -s], up = [-s * v, h, -c * v];
  if (driverEye) {
    // Driver.exe 005ABA3E: the parked horizontal angle stays fixed on resize.
    // Rotate around the head, with the far plane at the farthest corner.
    const { position, hfov, near, far } = driverEye;
    const focal = zoom / Math.tan(hfov / 2);
    return { centre: position, eye, right, up, distance: 0, projection: [
      focal, aspect * focal, (far + near) / (far - near), -2 * near * far / (far - near),
    ] };
  }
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
layout(location=4) in vec4 tangent;
uniform vec3 centre, right, up, eye;
uniform float distanceToCar;
uniform vec4 projection;
uniform vec2 pan;
out vec3 N, ray, bary;
out vec4 fibre;
out vec2 texcoord;
out float ao;
void main() {
  vec3 p = position - centre;
  ray = p - distanceToCar * eye;
  float depth = -dot(eye, ray);
  vec2 xy = vec2(dot(right,p), dot(up,p)) * projection.xy + pan * depth;
  gl_Position = vec4(xy, projection.z * depth + projection.w, depth);
  N = normal;
  fibre = tangent;
  texcoord = uv;
  ao = sky;
  bary = vec3(0);
  bary[gl_VertexID % 3] = 1.0;
}`;

// car_render.py: Paint.at, _studio_base, _shade_studio, _environment,
// _light and display(GARAGE_STUDIO). This is the garage lighting rig.
// Animated lamps and game post-processing are not simulated.
const SRGB = `
vec3 srgb(vec3 x) {
  return mix(1.055*pow(x,vec3(1.0/2.4))-0.055,12.92*x,lessThanEqual(x,vec3(0.0031308)));
}`;

const FRAGMENT = `#version 300 es
precision highp float;
in vec3 N, ray, bary;
in vec4 fibre;
in vec2 texcoord;
in float ao;
uniform sampler2D atlas, weaveMap;
uniform bool trim, carbon, emboss, embossNormal, ambientOnly, glassTexkill, glassFilter;
uniform bool paintInk, physicalInk;
uniform vec4 stripe; // optional linear palette RGB, w = present (#1202)
uniform vec2 coat;
uniform float cubeTint, paintReflection, normalScale;
uniform vec4 thread, gloss;
uniform float reflection, mipBias;
uniform vec3 right, up, eye, colour, tint2, tint3, inkTint;
uniform vec4 response; // diffuse, f0, reflection, gloss
uniform vec2 specular, pigment, decalScale;
uniform bool textured, chassis, packedMap, chrome, decal, blendPaint, glass, wire;
uniform bool trimAlpha, tintByAlpha, unlit, even;
uniform int lens;
uniform vec3 lensScale, lensBias;
uniform vec4 lensFresnel;
uniform vec2 lensStrength;
uniform vec4 glassColour;
uniform vec3 lampAmbient, lampSpec;
uniform vec2 lampHighlight;
uniform float lampScale, maxOpacity, cubeScale, envDampner;
uniform bool lampGlass, fm4, coverTexture;
uniform float clipAlpha;
out vec4 pixel;

vec3 linearRGB(vec3 s) {
  return mix(pow((s+0.055)/1.055,vec3(2.4)),s/12.92,lessThanEqual(s,vec3(0.04045)));
}
${SRGB}
// NumPy evaluates the constant term x**0 as 1 even at x=0. GLSL
// leaves pow(0,0) undefined for materials with a zero exponent.
float materialPower(float x, float exponent) {
  return exponent == 0.0 ? 1.0 : pow(x,exponent);
}
vec3 environment(vec3 d) {
  if (even) return vec3(0.45 + 0.15*d.y);
  vec3 floorLight = mix(vec3(0.015,0.015,0.016),vec3(0.06,0.06,0.065),clamp(1.0+4.0*d.y,0.0,1.0));
  vec3 sky = mix(vec3(0.04,0.0425,0.0475),vec3(0.25),sqrt(max(0.0,d.y)));
  float box = smoothstep(0.86,0.95,dot(d,normalize(vec3(0.45,0.75,-0.5))));
  return 2.0 * (mix(floorLight,sky,smoothstep(-0.02,0.06,d.y)) + 0.45*box);
}
// paint.diffuse_peak / diffuse_scales, GPCH 26 ClearDay and bright pass.
// The peak uses the independent Rec.601 and Rec.709 bounds (paint-re.md section 9).
float diffusePeak(vec3 weights) {
  float mid = dot(weights,vec3(0.4541,0.5171,0.6));
  float hemi = dot(weights,vec3(0.1474,0.1702,0.2));
  float sun = dot(weights,vec3(3,2.922901,2.553755));
  return mid + length(sun*normalize(vec3(0.25,0.76,-0.60)) + hemi*normalize(vec3(0.25,0.76,0.60)));
}
float diffuseScale(vec3 ink) {
  float peak = diffusePeak(ink*vec3(0.299,0.587,0.114));
  const float onset = 0.2+0.5, gain = 0.1*6.0*6.0, white = 5.0/1.625; // WHITE / exposure(LA_REF)
  if (peak <= onset) return 1.0;
  float peak709 = diffusePeak(ink*vec3(0.2125,0.7154,0.0721));
  return min(1.0,min((1.0+onset)/peak,(white/peak709+gain*onset/peak)/(1.0+gain)));
}
// _decal_base. Only a clipped paint stripe has an independent coat.
// Unlit retains the raw ink and face pigment for texture inspection.
vec3 decalBase(vec4 t, vec3 paint, float grazing) {
  vec3 ink = linearRGB(t.rgb)*decalScale.x*mix(inkTint,vec3(1),t.a);
  if (paintInk && stripe.w != 0.0) ink = stripe.rgb;
  if (!unlit && paintInk) {
    float edge = pow(grazing,5.0);
    if (clipAlpha >= 0.0) {
      float trans = 1.0-clamp(coat.y*mix(coat.x,1.0,edge),0.0,1.0);
      ink *= diffuseScale(ink)*trans;
      paint = (pigment.x == 5.0 ? tint2 : paint)*trans;
    } else if (pigment.x == 5.0) {
      ink *= diffuseScale(ink)*(1.0-clamp(0.9*paintReflection*mix(pigment.y,1.0,edge),0.0,1.0));
    }
  }
  return blendPaint ? mix(paint*decalScale.y,ink,t.a) : ink;
}

// _shade_trim and _shade_physical use _sky_occlusion, including its
// existing floor (TODO(fit, #550)). _shade_studio uses raw vertex AO.
float skyOcclusion(vec3 n) {
  float hem = (1.0+n.y)*0.5;
  return hem > 0.0 ? clamp(ao/hem,0.15,1.0) : 0.15;
}
float ambient(vec3 n, float occ) {
  return mix(0.007,0.62,(1.0+n.y)*0.5)*(0.4/0.62)*occ;
}
const float keyScale = 1.15/0.96; // GARAGE_STUDIO.key
float phong(vec3 reflected, vec3 key, float power) {
  if (even) return materialPower(max(dot(reflected,key),0.0),power);
  // car_render._sun: unit power, 25 degrees above the far horizon.
  vec3 away = vec3(-eye.x,0,-eye.z);
  float elevation = radians(25.0);
  vec3 sun = away/max(length(away),1e-9)*cos(elevation) + vec3(0,sin(elevation),0);
  return materialPower(max(dot(reflected,key),0.0),power)
       + materialPower(max(dot(reflected,sun),0.0),power);
}
// Native trim and non-paint decals share the physical light rig. See
// _shade_trim, _shade_physical and forza-materials.md, "Carbon fibre".
vec3 physical(vec3 base, vec4 t, vec3 n, vec3 r, vec3 key, float grazing) {
  vec3 albedo = base, bump = n;
  if (carbon) {
    vec3 bitangent = cross(fibre.xyz,n);
    vec3 strand = t.a < 0.5 ? bitangent : fibre.xyz;
    albedo = mix(base,thread.rgb,clamp(0.5-0.5*dot(r,strand),0.0,1.0));
    vec2 xy = texture(weaveMap,texcoord,mipBias).ag*2.0-1.0;
    bump = n*sqrt(max(0.0,1.0-dot(xy,xy))) - fibre.xyz*xy.x + bitangent*xy.y;
    bump /= max(length(bump),1e-9);
  }
  float occ = even ? 1.0 : skyOcclusion(n), exposure = even ? 1.0 : clamp(occ*1.6,0.0,1.0);
  float ndl = max(dot(bump,key),0.0);
  float diffuse = trim && ambientOnly ? 0.0 : ndl*(even ? 0.45 : 1.15*exposure);
  vec3 highlight = trim ? 25.0*gloss.rgb : vec3(specular.x); // DSF_SPECULAR
  float lobe = phong(reflect(r,bump),key,trim ? gloss.a : specular.y);
  float amb = even ? 0.55 : ambient(n,occ);
  float specScale = even ? 0.25 : keyScale*occ;
  vec3 lit = (even && carbon ? albedo : base)*amb + albedo*diffuse + highlight*lobe*specScale;
  // Ambient and reflection keep the unperturbed panel normal.
  vec3 env = clamp(environment(reflect(r,n)),0.0,1.0)*exposure;
  if (physicalInk) lit += env*linearRGB(t.rgb)*cubeTint;
  float f = mix(trim ? thread.a : response.y,1.0,pow(grazing,5.0));
  return mix(lit,env,clamp(f*(trim ? reflection : response.z),0.0,1.0));
}

// FORZA_CockpitEmboss_LOD1 (_shade_emboss, decal_shaders.py): tangent-space
// normal perturbation across ambient, diffuse, specular and reflection using
// the unflipped geometric normal and direct vertex AO (GPCH 169).
vec3 shadeEmboss(vec3 base, vec3 nRaw, vec3 r, vec3 key) {
  vec3 nUnit = nRaw / max(length(nRaw),1e-9);
  vec3 bump = nUnit;
  if (embossNormal) {
    vec4 nrm = texture(weaveMap,texcoord);
    float nx = 2.0*nrm.a - 1.0;
    float ny = 2.0*nrm.g - 1.0;
    float nz = sqrt(clamp(1.0 - nx*nx - ny*ny,0.0,1.0));
    float tLen = length(fibre.xyz);
    vec3 tVec = tLen > 1e-6 ? fibre.xyz/max(tLen,1e-9) : vec3(0.0);
    float handed = fibre.w >= 0.0 ? 1.0 : -1.0;
    vec3 bRaw = cross(nUnit,tVec)*handed;
    float bLen = length(bRaw);
    vec3 bVec = bLen > 1e-6 ? bRaw/max(bLen,1e-9) : vec3(0.0);
    vec3 rawBump = nz*nUnit + (normalScale*nx)*tVec + (normalScale*-ny)*bVec;
    float rbLen = length(rawBump);
    bump = rbLen > 1e-6 ? rawBump/max(rbLen,1e-9) : nUnit;
  }
  float occ = even ? 1.0 : clamp(ao,0.0,1.0);
  float amb = even ? 0.55 : ambient(bump,occ);
  float direct = max(dot(bump,key),0.0)*(even ? 0.45 : 1.15*occ);
  vec3 refl = reflect(r,bump);
  float lobe = phong(refl,key,max(gloss.y,1e-4));
  float spec = (25.0*gloss.x)*lobe*(even ? 0.25 : keyScale*occ);
  float cosV = clamp(-dot(bump,r),0.0,1.0);
  float f = clamp(gloss.w*mix(gloss.z,1.0,pow(1.0-cosV,5.0)),0.0,1.0);
  vec3 env = clamp(environment(refl),0.0,1.0)*occ;
  vec3 lit = base*(amb + direct) + spec;
  return mix(lit,env,f);
}

// _eval_backing_rgb, _shade_optics_glass and _shade_optics_cover with
// lamps off as in the garage. The square-space blend transmits (1-a)^2.
vec4 lampSurface(vec4 t, vec3 n, vec3 r, vec3 key, float grazing) {
  float occ = even ? 1.0 : skyOcclusion(n), exposure = even ? 1.0 : clamp(occ*1.6,0.0,1.0);
  float hl = clamp(0.5*dot(n,key)+0.5,0.0,1.0);
  hl *= hl;
  float direct = even ? (0.55 + 0.45*max(dot(n,key),0.0)) : hl*1.15*exposure;
  vec3 reflected = reflect(r,n);
  vec3 env = clamp(environment(reflected),0.0,1.0)*mix(1.0,exposure,envDampner);
  float raw = coat.y*mix(coat.x,1.0,pow(grazing,5.0)), f = clamp(raw,0.0,1.0);
  vec3 tex = linearRGB(t.rgb), gc = glassColour.rgb;
  vec3 col;
  float a;
  if (lens == 5) {
    float sp = materialPower(clamp(dot(reflected,key),0.0,1.0),lampHighlight.y)*lampHighlight.x*(even ? 0.25 : keyScale*occ);
    vec3 lit = coverTexture ? tex*lampScale*gc*direct : gc*(even ? direct : 0.4+0.6*hl)+sp*lampSpec;
    col = mix(lit,coverTexture ? env*tex : env,f);
    a = clamp(max(coverTexture ? t.a : 0.0,glassColour.a)+sp+raw,0.0,maxOpacity);
  } else {
    vec3 amb = lampAmbient*(even ? 0.3 : ambient(n,occ));
    vec3 dir = gc*lampScale*direct;
    if (lampGlass) col = tex*(gc*amb+mix(dir,env,f));
    else if (fm4) col = amb+tex*(dir+cubeScale*env);
    else col = tex*(gc*amb+dir+cubeScale*env);
    col = clamp(col,0.0,1024.0);
    if (lens == 3) return vec4(col,1);
    a = lampGlass ? maxOpacity : clamp(max(t.a,glassColour.a)+raw,0.0,maxOpacity);
  }
  return vec4(max(a*a*col,vec3(0)),clamp(a*(2.0-a),0.0,1.0));
}
void main() {
  vec4 t = texture(atlas,texcoord,carbon ? mipBias : 0.0);
  if (textured && t.a < clipAlpha) discard;
  if (glassTexkill && linearRGB(t.rgb).b < 0.01) discard; // _glass_texkill
  vec3 n = normalize(N), r = normalize(ray);
  if (dot(n,r)>0.0) n = -n;
  float grazing = clamp(1.0+dot(n,r),0.0,1.0);
  vec3 paint = unlit ? tint2 : mix(tint2,tint3,mix(pigment.y,1.0,materialPower(grazing,pigment.x)));
  vec3 base = chassis ? paint : colour;
  if (textured) {
    vec3 texel = linearRGB(t.rgb);
    if (decal) base = decalBase(t,paint,grazing);
    else if (trim || emboss) base = colour*texel*(tintByAlpha ? t.a : 1.0);
    else if (chassis) base = texel.rrr*mix(vec3(1),paint,t.b);
    else if (packedMap) base = texel.rrr;
    else if (!chrome) base = texel;
  }
  vec3 key = even ? normalize(-r + 0.35*up) : normalize(-0.5*right + vec3(0,0.55,0) + 0.55*eye);
  float alpha = trimAlpha ? t.a : 1.0;
  if (lens == 1) {
    vec3 filterRGB = max(linearRGB(t.rgb)*lensScale+lensBias,vec3(0));
    pixel = vec4(unlit ? pow(clamp(filterRGB,0.0,1.0),vec3(1.0/2.4)) : filterRGB,1);
  } else if (unlit) {
    // The inspector intentionally keeps the previous face-on transmission.
    if (glass || lens >= 4) alpha = 1.0-(1.0-response.y)*0.6;
    pixel = vec4(glass || lens >= 4 ? vec3(0) : srgb(clamp(base,0.0,1.0))*alpha,alpha);
  } else if (lens == 2) {
    float power = materialPower(1.0-grazing,lensFresnel.y);
    float weight = lensFresnel.x*power + lensFresnel.z;
    vec3 term = clamp(environment(reflect(r,n)),0.0,1.0)*max(mix(lensStrength.y,lensStrength.x,weight),0.0);
    vec3 add = term*term*(even ? 1.0 : clamp(skyOcclusion(n)*1.6,0.0,1.0));
    if (lensFresnel.w > 0.5 && textured) add *= t.a;
    pixel = vec4(add,min(1.0,max(add.r,max(add.g,add.b))));
  } else if (lens >= 3) {
    pixel = lampSurface(t,n,r,key,grazing);
  } else if (emboss) {
    pixel = vec4(shadeEmboss(base,N,r,key),1.0);
  } else if (trim || physicalInk) {
    pixel = vec4(physical(base,t,n,r,key,grazing)*alpha,alpha);
  } else {
    float f = mix(response.y,1.0,pow(grazing,5.0));
    float spec = (even ? 0.25 : 1.6562)*specular.x*materialPower(max(dot(n,normalize(key-r)),0.0),specular.y);
    float refl = f*response.z;
    vec3 env = environment(normalize(mix(n,reflect(r,n),response.w)));
    if (glass) {
      // _shade_glass: multiply destination RGB by GLASS_TINT, then add reflection.
      vec3 through = (1.0-f)*vec3(0.55,0.60,0.64);
      if (glassFilter) { pixel = vec4(through,1); return; }
      pixel = vec4(env*refl+spec,1.0-dot(through,vec3(1.0/3.0)));
    } else {
      float occ = even ? 1.0 : clamp(ao,0.0,1.0), direct = even ? 1.0 : 1.0+0.66*(occ-1.0);
      vec3 diffuse = base*(even ? 0.55+0.45*max(dot(n,key),0.0)
                                : 0.4*(1.0+n.y)*0.5*occ+1.15*max(dot(n,key),0.0)*direct);
      vec3 light = diffuse*response.x*(1.0-refl)+(env*refl+spec)*direct;
      if (chrome) light = packedMap && textured ? diffuse+(env+spec)*t.g*direct
                                               : diffuse*response.x+env*base*refl*occ+spec*direct;
      pixel = vec4(light,1);
    }
  }
  if (wire) {
    vec3 edge = smoothstep(vec3(0),fwidth(bary),bary);
    pixel.rgb = mix(vec3(1,0.72,0.19),pixel.rgb*0.45,min(edge.x,min(edge.y,edge.z)));
  }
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

function programFor(gl, vertex, fragment) {
  const program = gl.createProgram();
  try {
    for (const [type, source] of [[gl.VERTEX_SHADER, vertex], [gl.FRAGMENT_SHADER, fragment]]) {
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
    throw error;
  }
}

// shade() composites transparent layers in linear light. Resolve MSAA,
// undo premultiplication for display(GARAGE_STUDIO), then premultiply for
// the canvas. RGBA8 is the WebGL 2 fallback without HDR.
function studioTarget(gl) {
  const grade = programFor(gl, `#version 300 es
    void main() {
      vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
      gl_Position = vec4(p*2.0-1.0,0,1);
    }`, `#version 300 es
    precision highp float;
    uniform highp sampler2D scene;
    uniform bool neutral;
    out vec4 pixel;
    ${SRGB}
    void main() {
      vec4 c = texelFetch(scene,ivec2(gl_FragCoord.xy),0);
      vec3 rgb = c.rgb/max(c.a,1e-6);
      rgb = neutral ? clamp(rgb,0.0,1.0) : pow(clamp(rgb*vec3(1.3175,1,0.68),0.0,1.0),vec3(1.25));
      pixel = vec4(srgb(rgb)*c.a,c.a);
    }`);
  const neutralLocation = gl.getUniformLocation(grade, "neutral");
  const format = gl.getExtension("EXT_color_buffer_float") ? gl.RGBA16F : gl.RGBA8;
  const supported = f => gl.getInternalformatParameter(gl.RENDERBUFFER, f, gl.SAMPLES) ?? [];
  const depthSamples = supported(gl.DEPTH_COMPONENT24);
  const canvasSamples = gl.getParameter(gl.SAMPLES);
  const samples = supported(format).find(n => n <= canvasSamples && depthSamples.includes(n)) ?? 0;
  const target = gl.createFramebuffer(), resolve = gl.createFramebuffer();
  const colour = gl.createRenderbuffer(), depth = gl.createRenderbuffer();
  const texture = gl.createTexture();
  let w, h;
  function attach(buffer, type, point) {
    gl.bindRenderbuffer(gl.RENDERBUFFER, buffer);
    gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, type, w, h);
    gl.framebufferRenderbuffer(gl.FRAMEBUFFER, point, gl.RENDERBUFFER, buffer);
  }
  function check() {
    if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
      throw new Error("The graphics device could not allocate the studio buffers.");
    }
  }
  function begin(width, height) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, target);
    if (width === w && height === h) return;
    try {
      w = width;
      h = height;
      attach(colour, format, gl.COLOR_ATTACHMENT0);
      attach(depth, gl.DEPTH_COMPONENT24, gl.DEPTH_ATTACHMENT);
      check();
      gl.bindFramebuffer(gl.FRAMEBUFFER, resolve);
      gl.bindTexture(gl.TEXTURE_2D, texture);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      gl.texImage2D(gl.TEXTURE_2D, 0, format, w, h, 0, gl.RGBA, format === gl.RGBA8 ? gl.UNSIGNED_BYTE : gl.HALF_FLOAT, null);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
      check();
    } catch (error) {
      // A resize can invalidate the old attachments as well. Retry even at
      // the same size and leave the canvas available for Unlit inspection.
      w = h = undefined;
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      throw error;
    }
    gl.bindFramebuffer(gl.FRAMEBUFFER, target);
  }
  function display(neutral = false) {
    gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, resolve);
    gl.blitFramebuffer(0, 0, w, h, 0, 0, w, h, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.disable(gl.DEPTH_TEST);
    gl.useProgram(grade);
    gl.uniform1i(neutralLocation, neutral);
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  }
  function dispose() {
    gl.deleteTexture(texture);
    gl.deleteFramebuffer(target);
    gl.deleteFramebuffer(resolve);
    gl.deleteRenderbuffer(colour);
    gl.deleteRenderbuffer(depth);
    gl.deleteProgram(grade);
  }
  return { begin, display, dispose };
}

export function createRenderer(canvas, bytes) {
  const model = unpackModel(bytes);
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: true });
  if (!gl) throw new Error("Enable WebGL 2 in your browser to view this model.");
  let program, studio;
  try {
    program = programFor(gl, VERTEX, FRAGMENT);
    studio = studioTarget(gl);
  } catch (error) {
    if (program) gl.deleteProgram(program);
    releaseContext(gl);
    throw error;
  }
  const uniforms = {};
  for (let i = 0; i < gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS); i++) {
    const { name } = gl.getActiveUniform(program, i);
    uniforms[name] = gl.getUniformLocation(program, name);
  }
  const shared = { canvas, gl, program, studio, uniforms };
  let exterior, cockpit;
  function dispose() {
    gl.useProgram(null);
    cockpit?.dispose();
    exterior?.dispose();
    studio.dispose();
    gl.deleteProgram(program);
    releaseContext(gl);
  }
  try {
    exterior = uploadScene(shared, model);
  } catch (error) {
    dispose();
    throw error;
  }
  function loadCockpit(bytes) {
    const interior = unpackModel(bytes);
    if (!interior.driverEye) throw new Error("This package has no driver camera.");
    cockpit ??= uploadScene(shared, interior);
    return cockpit;
  }
  return { ...exterior, loadCockpit, dispose };
}

// Both scenes share a context and the studio target. Keep their vertex and
// texture buffers separate so toggling views never has to decode the car again.
function uploadScene({ canvas, gl, program, studio, uniforms }, model) {
  const buffer = gl.createBuffer();
  const textures = new Map();
  function dispose() {
    for (const texture of textures.values()) gl.deleteTexture(texture);
    gl.deleteBuffer(buffer);
  }
  const { bounds, vertexCount, materials, palette, driverEye } = model;
  gl.useProgram(program);
  try {
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    gl.bufferData(gl.ARRAY_BUFFER, model.vertices, gl.STATIC_DRAW);
    // A complete white texture also keeps untextured draws valid in WebGL.
    function upload(texture, carbon) {
      const key = texture?.offset;
      if (textures.has(key)) return;
      const { width, height } = texture || { width: 1, height: 1 };
      const pixels = texture ? model.payload.subarray(key, key + width * height * 4)
                             : new Uint8Array([255,255,255,255]);
      const handle = gl.createTexture();
      textures.set(key, handle);
      gl.bindTexture(gl.TEXTURE_2D, handle);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, width, height, 0, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      if (carbon) gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.generateMipmap(gl.TEXTURE_2D);
    }
    upload(null, false);
    // A selector can share its offset with an earlier ordinary trim.
    // Give the shared texture its carbon filter independent of draw order.
    for (const { texture, baseTextures, weave } of materials) {
      if (!weave) continue;
      if (texture) upload(texture, true);
      for (const map of baseTextures ?? []) if (map) upload(map, true);
      upload(weave, true);
    }
    for (const { texture, baseTextures, normalMap } of materials) {
      if (texture) upload(texture, false);
      for (const map of baseTextures ?? []) if (map) upload(map, false);
      if (normalMap) upload(normalMap, false);
    }
    gl.uniform1i(uniforms.weaveMap, 1);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, textures.get(undefined));
    gl.activeTexture(gl.TEXTURE0);
    if (gl.getError() !== gl.NO_ERROR) throw new Error("The graphics device could not load this model.");
  } catch (error) {
    dispose();
    throw error;
  }
  // MODL submodel order, falling back to _OPTICS_RANK for untagged draws.
  const rank = { trim_alpha: 0, optics_mul: 1, optics_refl: 2, optics_glass: 3, optics_cover: 3, lens: 3, glass: 4 };
  const lens = { optics_mul: 1, optics_refl: 2, optics_backing: 3, optics_glass: 4, optics_cover: 5 };
  const opaque = materials.filter(m => !Object.hasOwn(rank, m.kind));
  const transparent = materials.filter(m => Object.hasOwn(rank, m.kind)).sort((a,b) =>
    (a.layer ?? Infinity) - (b.layer ?? Infinity) || rank[a.kind] - rank[b.kind]);
  const u = uniforms;
  function draw(m, entry) {
    const { texture, baseTextures, trim, decal, optics, weave, emboss, normalMap } = m;
    // Only the body and paint-linked decals reference the car palette.
    // A decal with its own clear coat retains that material response.
    const paint = m.paint && entry ? entry.paint : m.paint;
    const sh = m.paletteShading && entry ? entry.shading : m.shading;
    // Multi-base decal/trim shaders select sheet 0..6 via g_vec3TintColour3MinusTintColour2.w
    // (car_render Paint.base_index); out-of-range or unbound slots fall back to sheet 0.
    const slot = entry?.paint?.base_index ?? 0;
    const baseTex = (Number.isInteger(slot) && slot >= 0 && slot < baseTextures?.length && baseTextures[slot]) || texture;
    const hasNormal = Boolean(emboss && normalMap);
    gl.bindTexture(gl.TEXTURE_2D, textures.get(baseTex?.offset));
    gl.uniform1i(u.carbon, Boolean(weave));
    gl.uniform1i(u.emboss, Boolean(emboss));
    gl.uniform1i(u.embossNormal, hasNormal);
    if (weave) {
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, textures.get(weave.offset));
      gl.activeTexture(gl.TEXTURE0);
      // drawArrays adds first to every attribute. Rebase the packed
      // tangent range so it needs no padding for non-carbon vertices.
      gl.enableVertexAttribArray(4);
      gl.vertexAttribPointer(4, 3, gl.FLOAT, false, 0, m.fibreOffset - m.first * 3 * 4);
      gl.uniform1f(u.mipBias, trim.tint[3]);
    } else if (hasNormal) {
      gl.activeTexture(gl.TEXTURE1);
      gl.bindTexture(gl.TEXTURE_2D, textures.get(normalMap.offset));
      gl.activeTexture(gl.TEXTURE0);
      gl.enableVertexAttribArray(4);
      gl.vertexAttribPointer(4, 4, gl.FLOAT, false, 0, m.tangentOffset - m.first * 4 * 4);
    }
    gl.uniform1i(u.trim, Boolean(trim));
    if (trim) {
      gl.uniform4fv(u.thread, trim.thread);
      gl.uniform4fv(u.gloss, trim.gloss);
      gl.uniform1f(u.reflection, trim.reflection);
      gl.uniform1i(u.ambientOnly, Boolean(trim.mode[2]));
    }
    if (emboss) {
      gl.uniform4fv(u.gloss, emboss.gloss);
      gl.uniform1f(u.normalScale, emboss.normal_scale);
    }
    gl.uniform1i(u.textured, Boolean(baseTex && (!trim || trim.mode[0])));
    gl.uniform1i(u.chassis, m.kind === "paint" || m.kind === "metallic");
    gl.uniform1i(u.packedMap, m.packed);
    gl.uniform1i(u.chrome, m.kind === "chrome");
    gl.uniform1i(u.glass, m.kind === "glass");
    gl.uniform1i(u.glassTexkill, Boolean(m.glassTexkill));
    gl.uniform1i(u.trimAlpha, m.kind === "trim_alpha");
    gl.uniform1i(u.tintByAlpha, Boolean(trim?.mode[1]));
    gl.uniform1i(u.lens, lens[m.kind] ?? 0);
    if (m.kind === "optics_mul") {
      gl.uniform3fv(u.lensScale, optics.scale);
      gl.uniform3fv(u.lensBias, optics.bias);
    } else if (m.kind === "optics_refl") {
      gl.uniform4f(u.lensFresnel, optics.fresnel_scale, optics.fresnel_power, optics.fresnel_bias_a, optics.inv_slot_scale < 0 ? 1 : 0);
      gl.uniform2f(u.lensStrength, optics.direct, optics.glancing);
    } else if (optics) {
      gl.uniform2f(u.coat, optics.f0, optics.fresnel_scalar);
      gl.uniform4fv(u.glassColour, optics.glass_color);
      gl.uniform3fv(u.lampAmbient, optics.ambient_color);
      gl.uniform3fv(u.lampSpec, optics.spec_color);
      gl.uniform2f(u.lampHighlight, optics.spec_intensity, optics.spec_power);
      gl.uniform1f(u.lampScale, optics.paint_scale);
      gl.uniform1f(u.maxOpacity, optics.max_opacity);
      gl.uniform1f(u.cubeScale, optics.cube_scale);
      gl.uniform1f(u.envDampner, optics.env_dampner);
      gl.uniform1i(u.lampGlass, optics.is_lamp_glass);
      gl.uniform1i(u.fm4, optics.is_fm4);
      gl.uniform1i(u.coverTexture, optics.is_textured);
    }
    gl.uniform1i(u.decal, Boolean(decal));
    gl.uniform1i(u.paintInk, decal?.program === "paint");
    gl.uniform1i(u.physicalInk, Boolean(decal && !m.paletteShading));
    if (decal) {
      if (paint.stripe) gl.uniform4f(u.stripe, ...paint.stripe, 1);
      else gl.uniform4f(u.stripe, 0, 0, 0, 0);
      gl.uniform2fv(u.coat, decal.decal_coat);
      gl.uniform1f(u.cubeTint, decal.cube_tint);
      gl.uniform1f(u.paintReflection, paint.reflection);
    }
    gl.uniform1i(u.blendPaint, Boolean(decal?.paint_blend));
    gl.uniform1f(u.clipAlpha, m.alphaTest ? 0.5 : trim?.clip ?? -1);
    // _base uses ordinary textures directly. Only _shade_trim and _shade_emboss
    // multiply by their tint. Chrome keeps its base even with a texture bound.
    const colour = baseTex && m.kind !== "chrome" ? [1,1,1] : m.colour;
    gl.uniform3fv(u.colour, trim ? trim.tint.slice(0,3) : emboss ? emboss.tint.slice(0,3) : colour);
    gl.uniform3fv(u.tint2, paint?.c2 ?? m.colour);
    gl.uniform3fv(u.tint3, paint?.c3 ?? m.colour);
    gl.uniform2f(u.pigment, paint?.power ?? 1, paint?.bias ?? 0);
    gl.uniform3fv(u.inkTint, decal?.ink_tint ?? [1,1,1]);
    gl.uniform2f(u.decalScale, decal?.scale ?? 1, decal?.paint_scale ?? 1);
    gl.uniform4f(u.response, sh.diffuse, sh.f0, sh.reflect, sh.gloss);
    gl.uniform2f(u.specular, sh.highlight, sh.power);
    gl.drawArrays(gl.TRIANGLES, m.first, m.count);
    if (weave || hasNormal) gl.disableVertexAttribArray(4);
  }
  function render(view) {
    const { width, height } = canvas;
    const cam = camera(bounds, width / height, view, driverEye);
    const unlit = Boolean(view.unlit);
    const even = !unlit && Boolean(view.even);
    gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
    for (const [index, size, offset] of [[0,3,0],[1,3,3],[2,2,6],[3,1,8]]) {
      gl.enableVertexAttribArray(index);
      gl.vertexAttribPointer(index, size, gl.FLOAT, false, 36, offset * 4);
    }
    gl.useProgram(program);
    if (unlit) gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    else studio.begin(width, height);
    gl.viewport(0, 0, width, height);
    gl.enable(gl.DEPTH_TEST);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    for (const name of ["centre", "right", "up", "eye"]) gl.uniform3fv(u[name], cam[name]);
    gl.uniform1f(u.distanceToCar, cam.distance);
    gl.uniform4fv(u.projection, cam.projection);
    gl.uniform2fv(u.pan, view.pan);
    gl.uniform1i(u.wire, view.wire);
    gl.uniform1i(u.unlit, unlit);
    gl.uniform1i(u.even, even);
    const entry = palette[view.colour];
    for (const m of opaque) draw(m, entry);
    gl.enable(gl.BLEND);
    gl.depthMask(false);
    for (const m of transparent) {
      if (unlit && m.kind === "optics_refl") continue;
      // rasterize culls native optics and alpha trim. Keep the Unlit
      // inspector double-sided so it can still show both sides of a map.
      if (unlit || m.kind === "glass" || m.kind === "lens") gl.disable(gl.CULL_FACE);
      else gl.enable(gl.CULL_FACE);
      if (m.kind === "optics_mul" || (m.kind === "glass" && !unlit)) {
        gl.blendFuncSeparate(gl.DST_COLOR, gl.ZERO, gl.ZERO, gl.ONE);
        gl.uniform1i(u.glassFilter, true);
        draw(m, entry);
        gl.uniform1i(u.glassFilter, false);
        if (m.kind === "optics_mul") continue;
      }
      if (m.kind === "optics_refl") {
        gl.blendEquationSeparate(gl.FUNC_ADD, gl.MAX);
        gl.blendFunc(gl.ONE, gl.ONE);
      } else if (m.kind === "glass" && !unlit) {
        gl.blendFuncSeparate(gl.ONE, gl.ONE, gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      } else gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
      draw(m, entry);
      if (m.kind === "optics_refl") gl.blendEquation(gl.FUNC_ADD);
    }
    gl.disable(gl.CULL_FACE);
    gl.depthMask(true);
    gl.disable(gl.BLEND);
    if (!unlit) studio.display(even);
  }
  const swatches = palette.map(({ swatch, stripe, paint }) => ({ rgb: swatch, stripe, metallic: paint.metallic }));
  return { render, dispose, triangles: vertexCount / 3, swatches, driverEye };
}
