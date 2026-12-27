import { MercatorCoordinate } from 'maplibre-gl';

import { camera, mercator } from './fixtures/riverside';
import {
  Box, Vec3, boxOnMap, depthPerUnit, distance, eye, mercatorPerMetre, multiply, outside, pixelsAtOne, placeOnMap, planes, radii,
  regionBox, zoomTo,
} from './matrix';

const apply = (m: ArrayLike<number>, [x, y, z]: Vec3) =>
  [0, 1, 2, 3].map((r) => m[r] * x + m[4 + r] * y + m[8 + r] * z + m[12 + r]);
const seen = (m: ArrayLike<number>, p: Vec3) => {
  const [x, y, , w] = apply(m, p);
  return [x / w, y / w];
};

const STREET: Vec3 = [-50, -20, 1000];
const perMetre = mercatorPerMetre(STREET[1]);
const south: Vec3 = [-50, -20.002, 1100]; // about 221 m south of the street and 100 m higher
const main = camera(south, STREET);

describe('places on the map', () => {
  it.each([[-50, -20], [13.4, 52.5], [77.2, 28.6]])('puts metres where MapLibre has them at %f, %f', (lon, lat) => {
    const m = placeOnMap([lon, lat, 800], mercatorPerMetre(lat));
    const [kx, ky] = radii(lat);
    const degrees = 180 / Math.PI;
    // 60 m east, 25 m up, 90 m south (z points south in a tile)
    const [x, y, z] = apply(m, [60, 25, 90]);
    const there = MercatorCoordinate.fromLngLat([lon + (60 / kx) * degrees, lat - (90 / ky) * degrees], 825);
    const metre = mercatorPerMetre(lat);
    expect(Math.abs(x - there.x) / metre).toBeLessThan(0.001);
    expect(Math.abs(y - there.y) / metre).toBeLessThan(0.01);
    expect(Math.abs(z / metre - 825)).toBeLessThan(0.001);
  });

  it('gives the same place for a box and for its corners', () => {
    const origin: Vec3 = [-50, -20, 1000];
    const box: Box = [-100, -5, -40, 200, 30, 60];
    const [x0, y0, low, x1, y1, high] = boxOnMap(box, origin);
    const m = placeOnMap(origin, perMetre);
    expect(apply(m, [-100, -5, -40]).slice(0, 3)).toEqual([x0, y0, low * perMetre].map((v) => expect.closeTo(v, 12)));
    expect(apply(m, [200, 30, 60]).slice(0, 3)).toEqual([x1, y1, high * perMetre].map((v) => expect.closeTo(v, 12)));
  });

  it('reads the bounding region of a tile: north is towards negative z', () => {
    const rad = Math.PI / 180;
    const box = regionBox([-50.001 * rad, -20.001 * rad, -49.999 * rad, -20 * rad, 990, 1020], [-50, -20, 1000]);
    expect(box.map((v) => Math.round(v))).toEqual([-105, -10, 0, 105, 20, 111]);
  });
});

describe('the view', () => {
  it('finds the place of the viewer', () => {
    const from = mercator(south, perMetre);
    eye(main).forEach((v, i) => expect(Math.abs(v - from[i]) / perMetre).toBeLessThan(0.01));
  });

  it('knows how large a metre is on the screen', () => {
    // 90 degrees wide: at a distance of 1 m, 2 m fill the whole width
    expect(pixelsAtOne(main, 1000)).toBeCloseTo(500, 6);
    expect(depthPerUnit(main) * perMetre).toBeCloseTo(1, 9);
  });

  it('tells what is out of sight', () => {
    const view = planes(main);
    const around = (p: Vec3, r = 5): Box => {
      const [x, y, z] = mercator(p, perMetre);
      const d = r * perMetre;
      return [x - d, y - d, z - d, x + d, y + d, z + d];
    };
    expect(outside(view, around(STREET))).toBe(false);
    expect(outside(view, around([-50, -20.01, 1000]))).toBe(true); // behind the viewer
    expect(outside(view, around([-49.98, -20, 1000]))).toBe(true); // 2 km to the side
    expect(outside(view, around([-49.98, -20, 1000], 2500))).toBe(false); // so large that it reaches into the view
  });

  it('measures the distance to the nearest side of a box', () => {
    const box: Box = [0, 0, 0, 10, 10, 10];
    expect(distance([5, 5, 5], box)).toBe(0);
    expect(distance([13, 14, 5], box)).toBe(5);
  });

  it('cuts out the surroundings of a pixel', () => {
    const p = mercator([-49.9995, -20.0002, 1003], perMetre);
    const [x, y] = seen(main, p);
    const pixel = [((x + 1) / 2) * 800, ((1 - y) / 2) * 800];
    const near = zoomTo(main, pixel[0], pixel[1], 9, 800, 800);
    seen(near, p).forEach((v) => expect(v).toBeCloseTo(0, 6)); // now in the middle
    const shifted = zoomTo(main, pixel[0] - 4.5, pixel[1], 9, 800, 800);
    expect(seen(shifted, p)[0]).toBeCloseTo(1, 6); // 4.5 of 9 pixels to the right: at the edge
  });

  it('multiplies in the order of WebGL', () => {
    const move = new Float64Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 5, 6, 7, 1]);
    const scale = new Float64Array([2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1]);
    expect(apply(multiply(scale, move), [1, 1, 1])).toEqual([12, 14, 16, 1]);
  });
});
