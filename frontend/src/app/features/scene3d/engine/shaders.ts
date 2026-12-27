/** The two programs of the 3D layer: solid shapes and conductors, each also in a version that draws element numbers. */

const VERSION = '#version 300 es\nprecision highp float;\nprecision highp int;\n';

/** Colour an element was given (study results), selection and pointer: shared by both programs. */
const STATE = `
uniform highp sampler2D uState;
uniform int uSelected;
uniform int uHovered;
const vec3 HIGHLIGHT = vec3(0.02, 0.55, 1.0);
vec4 stateOf(int feature) {
  int width = textureSize(uState, 0).x;
  return texelFetch(uState, ivec2(feature % width, feature / width), 0);
}`;

/** Element number + 1 in the first two bytes, number of the tile in the others. */
const NUMBER = `
uniform int uTile;
vec4 number(int feature) {
  int f = feature + 1;
  return vec4(f & 255, f >> 8, uTile & 255, uTile >> 8) / 255.0;
}`;

const SRGB = `
vec3 srgb(vec3 c) {
  return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c));
}`;

export const SOLID_VERTEX = `${VERSION}
layout(location = 0) in vec3 aPosition;
layout(location = 1) in vec3 aNormal;
layout(location = 2) in vec4 aColour;
layout(location = 3) in vec3 aMove;
layout(location = 4) in vec4 aTurn;
layout(location = 5) in uint aFeature;
uniform mat4 uMatrix;
out vec3 vNormal;
out vec3 vColour;
flat out int vFeature;
vec3 turned(vec3 v) { return v + 2.0 * cross(aTurn.xyz, cross(aTurn.xyz, v) + aTurn.w * v); }
void main() {
  gl_Position = uMatrix * vec4(turned(aPosition) + aMove, 1.0);
  vNormal = turned(aNormal);
  vColour = aColour.rgb;
  vFeature = int(aFeature);
}`;

export const SOLID_FRAGMENT = `${VERSION}${STATE}${SRGB}
in vec3 vNormal;
in vec3 vColour;
flat in int vFeature;
out vec4 colour;
const vec3 SUN = vec3(-0.48, 0.77, 0.42);
void main() {
  vec3 n = normalize(vNormal);
  vec3 light = mix(vec3(0.34, 0.33, 0.30), vec3(0.62, 0.66, 0.72), n.y * 0.5 + 0.5)
    + vec3(0.72, 0.69, 0.62) * max(dot(n, SUN), 0.0);
  vec4 state = stateOf(vFeature);
  vec3 c = mix(vColour, state.rgb, state.a) * light;
  if (vFeature == uSelected) c = mix(c, HIGHLIGHT * (0.45 + 0.75 * light.g), 0.7);
  else if (vFeature == uHovered) c = mix(c, HIGHLIGHT, 0.3);
  colour = vec4(srgb(c), 1.0);
}`;

export const SOLID_NUMBERS = `${VERSION}${NUMBER}
flat in int vFeature;
out vec4 colour;
void main() { colour = number(vFeature); }`;

/**
 * A conductor is 1 to 3 cm thick: thinner than a pixel from a few metres on. Every segment becomes a flat strip that
 * faces the viewer, as wide as the wire but never thinner than uThinnest pixels, with soft edges.
 */
export const WIRE_VERTEX = `${VERSION}${STATE}
layout(location = 0) in vec3 aStart;
layout(location = 1) in vec3 aEnd;
layout(location = 2) in uvec4 aLook; // radius in 0.1 mm (of a post: 2 mm), phase, surface, LEAD + LOW_VOLTAGE + POST
layout(location = 3) in uint aFeature;
uniform mat4 uMatrix;
uniform vec2 uView;
uniform float uPixels; // that one metre covers at depth 1
uniform float uThinnest;
uniform float uNear;
uniform float uFar; // depth where the scene ends
uniform int uHidden; // bits of aLook.w that are not drawn
out float vAcross;
out float vHalf;
out float vEdge;
out float vStrength;
flat out ivec3 vLook;
flat out int vFeature;
const int LOW_VOLTAGE = 2;
const int POST = 4;
void main() {
  gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
  vFeature = int(aFeature);
  vLook = ivec3(aLook.yzw);
  if ((vLook.z & uHidden) != 0) return;
  vec4 a = uMatrix * vec4(aStart, 1.0);
  vec4 b = uMatrix * vec4(aEnd, 1.0);
  if (a.w < uNear && b.w < uNear) return;
  if (a.w < uNear) a = mix(b, a, (b.w - uNear) / (b.w - a.w));
  if (b.w < uNear) b = mix(a, b, (a.w - uNear) / (a.w - b.w));
  vec2 way = (b.xy / b.w - a.xy / a.w) * uView;
  way = dot(way, way) > 1e-8 ? normalize(way) : vec2(1.0, 0.0);
  float along = float(gl_VertexID & 1);
  float side = float(gl_VertexID >> 1) * 2.0 - 1.0;
  vec4 p = along > 0.5 ? b : a;
  bool post = (vLook.z & POST) != 0;
  float real = 2.0 * float(aLook.x) * (post ? 2e-3 : 1e-4) * uPixels / p.w;
  bool chosen = vFeature == uSelected || vFeature == uHovered;
  // A study's value is shown as a band with a dark edge: a pale colour would be lost on a pale ground
  bool valued = stateOf(vFeature).a > 0.0;
  vEdge = valued && !chosen ? uThinnest * 0.9 : 0.0;
  float width = max(real, uThinnest * (chosen ? 2.4 : valued ? 4.2 : 1.0));
  // Thinner than a pixel, a line gets paler instead: a post as it would really look, a wire less than that
  float faint = (vLook.z & LOW_VOLTAGE) != 0 ? 0.16 : 0.45;
  float strength = post ? max(real / width, 0.55) : clamp(faint + 9.0 * real / uThinnest, faint, 1.0);
  vStrength = chosen ? 1.0 : (valued ? 1.0 : strength) * smoothstep(1.0, 0.75, p.w / uFar);
  vHalf = width * 0.5;
  vAcross = side * (vHalf + 1.0);
  vec2 offset = vec2(-way.y, way.x) * vAcross + way * (along * 2.0 - 1.0) * 0.5;
  gl_Position = vec4(p.xy + offset * 2.0 / uView * p.w, p.zw);
}`;

export const WIRE_FRAGMENT = `${VERSION}${STATE}${SRGB}
in float vAcross;
in float vHalf;
in float vEdge;
in float vStrength;
flat in ivec3 vLook;
flat in int vFeature;
uniform vec3 uPhases[5];
uniform vec3 uSurfaces[6];
uniform bool uByPhase;
out vec4 colour;
const vec3 EDGE = vec3(0.03, 0.035, 0.045);
void main() {
  float cover = clamp(vHalf + 0.5 - abs(vAcross), 0.0, 1.0);
  if (cover <= 0.0) discard;
  float t = clamp(abs(vAcross) / max(vHalf, 0.5), 0.0, 1.0);
  float round = vHalf > 1.5 ? 0.45 + 0.75 * sqrt(1.0 - t * t) : 1.0;
  vec3 c = uByPhase && vLook.x > 0 ? uPhases[vLook.x] : uSurfaces[vLook.y];
  vec4 state = stateOf(vFeature);
  c = mix(c, state.rgb, state.a) * (vEdge > 0.0 ? 1.0 : round);
  c = mix(c, EDGE, clamp(abs(vAcross) - vHalf + vEdge, 0.0, 1.0) * step(0.01, vEdge));
  if (vFeature == uSelected || vFeature == uHovered) c = HIGHLIGHT * round;
  float alpha = cover * vStrength;
  colour = vec4(srgb(min(c, 1.0)) * alpha, alpha);
}`;

export const WIRE_NUMBERS = `${VERSION}${NUMBER}
in float vAcross;
in float vHalf;
flat in ivec3 vLook;
flat in int vFeature;
out vec4 colour;
void main() {
  if (abs(vAcross) > vHalf) discard;
  colour = number(vFeature);
}`;

export function compile(gl: WebGL2RenderingContext, vertex: string, fragment: string): Program {
  const program = gl.createProgram();
  for (const [type, source] of [
    [gl.VERTEX_SHADER, vertex],
    [gl.FRAGMENT_SHADER, fragment],
  ] as const) {
    const shader = gl.createShader(type)!;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
    gl.deleteShader(shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
    const [v, f] = gl.getAttachedShaders(program) ?? [];
    const why = [gl.getProgramInfoLog(program), v && gl.getShaderInfoLog(v), f && gl.getShaderInfoLog(f)];
    throw new Error(`The 3D view cannot be drawn on this device: ${why.filter(Boolean).join(' ')}`);
  }
  const uniforms: Record<string, WebGLUniformLocation> = {};
  const count = gl.getProgramParameter(program, gl.ACTIVE_UNIFORMS) as number;
  for (let i = 0; i < count; i++) {
    const { name } = gl.getActiveUniform(program, i)!;
    uniforms[name.replace('[0]', '')] = gl.getUniformLocation(program, name)!;
  }
  return { program, uniforms };
}

export interface Program {
  program: WebGLProgram;
  uniforms: Record<string, WebGLUniformLocation>;
}
