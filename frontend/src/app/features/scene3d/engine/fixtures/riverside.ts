/** A made-up street, as gridwright-3d writes it (gridwright-3d/tests/browser_fixture.py). Only for tests. */
import data from './riverside.json';
import { Mat4, Vec3, mercatorPerMetre, multiply } from '../matrix';

export const tileset = data.tileset;
/** Longitude, latitude and ground height of every pole of the data. */
export const poles = data.poles as unknown as Record<string, [number, number, number]>;
export const names = Object.keys(data.tiles);

export function tile(name: string): ArrayBuffer {
  const text = atob((data.tiles as Record<string, string>)[name]);
  return Uint8Array.from(text, (c) => c.charCodeAt(0)).buffer;
}

/** Mercator coordinates of a place, as MapLibre computes them. */
export function mercator([lon, lat, height]: Vec3, perMetre: number): Vec3 {
  const s = Math.sin((lat * Math.PI) / 180);
  return [(lon + 180) / 360, 0.5 - Math.log((1 + s) / (1 - s)) / (4 * Math.PI), height * perMetre];
}

/** The matrix of a camera at one place that looks at another one: 90 degrees wide, square. */
export function camera(from: Vec3, to: Vec3): Mat4 {
  const perMetre = mercatorPerMetre(to[1]);
  const [a, b] = [mercator(from, perMetre), mercator(to, perMetre)];
  const unit = (v: number[]) => v.map((x) => x / Math.hypot(...v));
  const cross = (u: number[], v: number[]) => [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
  const ahead = unit(b.map((v, i) => v - a[i]));
  const side = unit(cross([0, 0, 1], ahead)); // Mercator coordinates are left-handed: y points south
  const up = cross(ahead, side);
  const look = new Float64Array(16);
  [side, up, ahead].forEach((axis, r) => {
    for (let c = 0; c < 3; c++) look[c * 4 + r] = axis[c] / perMetre;
    look[12 + r] = -(axis[0] * a[0] + axis[1] * a[1] + axis[2] * a[2]) / perMetre;
  });
  look[15] = 1;
  const [near, far] = [1, 20000];
  const lens = new Float64Array(16);
  lens[0] = lens[5] = lens[11] = 1;
  lens[10] = (far + near) / (far - near);
  lens[14] = (-2 * far * near) / (far - near);
  return multiply(lens, look);
}
