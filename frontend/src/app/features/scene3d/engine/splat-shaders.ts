/** The programs that draw Gaussian splats and lay them over the map. */
import { COLOURS } from './splat-tiles';

const VERSION = '#version 300 es\nprecision highp float;\nprecision highp int;\n';
/** Sides that the outline of a capture may have. */
export const EDGES = 24;

/**
 * One splat: the shadow that an ellipsoid throws onto the screen, a soft ellipse. The numbers of the splats come in the
 * order in which they are drawn; what is known about each lies in a texture (see `packed` in splat-tiles.ts).
 */
export const SPLAT_VERTEX = `${VERSION}
layout(location = 0) in uint aNumber;
uniform highp usampler2DArray uSplats;
uniform mat4 uMatrix;
uniform vec3 uEye;
uniform vec2 uHalf;   // half the width and height of the picture in pixels
uniform float uUnit;  // depth of one unit of the capture
uniform float uScale; // metres per unit
out vec2 vAt;
flat out vec4 vColour;
flat out float vAway;
const float SMOOTH = 0.25;       // square pixels every splat is widened by, so that nothing is finer than the pixels
const float FAINT = 1.0 / 255.0; // what holds back less of the light cannot be seen
const float BEHIND = 1.0;        // metres by which splats lie farther back than they are: the model is in front
const float WIDEST = 700.0;      // pixels
void main() {
  gl_Position = vec4(0.0, 0.0, 2.0, 1.0); // out of sight, until all is well
  int inTile = int(aNumber & 16383u);
  ivec3 texel = ivec3((inTile & 127) * 2, inTile >> 7, int(aNumber >> 14));
  uvec4 one = texelFetch(uSplats, texel, 0);
  vec3 at = uintBitsToFloat(one.xyz);
  vec4 clip = uMatrix * vec4(at, 1.0);
  if (clip.w * uScale <= uUnit * 0.5) return; // nearer than half a metre
  vec2 middle = clip.xy / clip.w;
  if (any(greaterThan(abs(middle), vec2(1.5)))) return;
  uvec4 two = texelFetch(uSplats, texel + ivec3(1, 0, 0), 0);
  vec2 s0 = unpackHalf2x16(two.x), s1 = unpackHalf2x16(two.y), s2 = unpackHalf2x16(two.z);
  mat3 spread = mat3(s0.x, s0.y, s1.x, s0.y, s1.y, s2.x, s1.x, s2.x, s2.y);

  // how the place on the screen changes with the place in space
  vec3 rowX = vec3(uMatrix[0].x, uMatrix[1].x, uMatrix[2].x);
  vec3 rowY = vec3(uMatrix[0].y, uMatrix[1].y, uMatrix[2].y);
  vec3 rowW = vec3(uMatrix[0].w, uMatrix[1].w, uMatrix[2].w);
  vec3 dx = (rowX - middle.x * rowW) * (uHalf.x / clip.w);
  vec3 dy = (rowY - middle.y * rowW) * (uHalf.y / clip.w);
  vec3 sx = spread * dx, sy = spread * dy;
  float a = dot(dx, sx), b = dot(dx, sy), c = dot(dy, sy);
  float before = max(a * c - b * b, 0.0);
  a += SMOOTH;
  c += SMOOTH;
  // widened, a splat spreads what it holds back over a larger area
  float opacity = float(two.w) / 65535.0 * sqrt(clamp(before / (a * c - b * b), 0.0, 1.0));
  if (opacity <= FAINT) return;

  float mean = 0.5 * (a + c);
  float apart = length(vec2(0.5 * (a - c), b));
  float wide = mean + apart, narrow = max(mean - apart, 0.5 * SMOOTH);
  vec2 axis = abs(b) > 1e-6 ? normalize(vec2(b, wide - a)) : a >= c ? vec2(1.0, 0.0) : vec2(0.0, 1.0);
  float reach = min(3.0, sqrt(2.0 * log(opacity / FAINT))); // standard deviations, where it has become faint
  vAt = (vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0 - 1.0) * reach;
  vec2 pixels = vAt.x * min(sqrt(wide), WIDEST) * axis + vAt.y * min(sqrt(narrow), WIDEST) * vec2(-axis.y, axis.x);

  vec4 back = clip + uMatrix * vec4(normalize(at - uEye) * (BEHIND / uScale), 0.0);
  gl_Position = vec4(middle + pixels / uHalf, back.z / back.w, 1.0);
  vec3 colour = vec3(uvec3(one.w, one.w >> 10, one.w >> 20) & 1023u) / 1023.0 * ${COLOURS.span.toFixed(1)} + ${COLOURS.least.toFixed(1)};
  vColour = vec4(max(colour, 0.0), opacity);
  vAway = back.w / uUnit * uScale;
}`;

/** Colour, and distance in metres, both weighted with what the splat holds back of the light. */
export const SPLAT_FRAGMENT = `${VERSION}
in vec2 vAt;
flat in vec4 vColour;
flat in float vAway;
layout(location = 0) out vec4 colour;
layout(location = 1) out vec4 away;
void main() {
  float r = dot(vAt, vAt);
  if (r > 9.0) discard;
  float holds = vColour.a * exp(-0.5 * r);
  colour = vec4(vColour.rgb * holds, holds);
  away = vec4(vAway * holds, 0.0, 0.0, holds);
}`;

/** A triangle that covers the whole picture. */
export const COVER_VERTEX = `${VERSION}
out vec2 vAt;
void main() {
  vAt = vec2(gl_VertexID & 1, gl_VertexID >> 1) * 2.0;
  gl_Position = vec4(vAt * 2.0 - 1.0, 0.0, 1.0);
}`;

/** How far away splats may be: as far as the map, except in the area of the capture. There the splats are what is there. */
export const LIMIT_FRAGMENT = `${VERSION}
in vec2 vAt;
uniform highp sampler2D uGround;
uniform mat4 uBack;             // from the screen to the frame of the capture
uniform vec3 uEdges[${EDGES}];  // of its area: x and z of the inner normal, distance
uniform int uEdgeCount;
uniform vec2 uRange;            // of the depth values of the map
void main() {
  float ground = texelFetch(uGround, ivec2(vAt * vec2(textureSize(uGround, 0))), 0).r;
  float depth = min(1.0, (ground - uRange.x) / (uRange.y - uRange.x));
  gl_FragDepth = depth;
  if (uEdgeCount == 0) return;
  vec4 p = uBack * vec4(vAt * 2.0 - 1.0, depth * 2.0 - 1.0, 1.0);
  p /= p.w;
  float inside = 1.0;
  for (int i = 0; i < uEdgeCount; i++) inside = min(inside, dot(uEdges[i].xy, p.xz) + uEdges[i].z);
  if (inside > 0.0) gl_FragDepth = 1.0;
}`;

/**
 * The finished picture onto the map. Large even surfaces are often see-through in a capture, as nothing in the photos told
 * the trainer that something is there. The map must not shine through them: they are filled with half of what is missing
 * in their own colour, which came closest to the photos.
 */
export const PICTURE_FRAGMENT = `${VERSION}
in vec2 vAt;
uniform sampler2D uColour;
uniform float uOpacity;
out vec4 colour;
void main() {
  vec4 c = texture(uColour, vAt);
  float cover = smoothstep(0.05, 0.4, c.a) * uOpacity;
  colour = vec4(c.rgb / max(c.a, 0.004) * mix(0.5, 1.0, c.a), 1.0) * cover;
}`;

/** The depth of the picture, where it covers the map. */
export const DEPTH_FRAGMENT = `${VERSION}
in vec2 vAt;
uniform sampler2D uColour;
uniform highp sampler2D uAway;
uniform vec2 uDepth;  // depth = x + y / distance
uniform vec2 uRange;
void main() {
  float holds = texture(uColour, vAt).a;
  if (holds < 0.35) discard;
  float depth = uDepth.x + uDepth.y * holds / texture(uAway, vAt).r;
  gl_FragDepth = mix(uRange.x, uRange.y, depth * 0.5 + 0.5);
}`;
