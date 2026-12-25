import { signal } from '@angular/core';

export type ViewBox = [number, number, number, number];

/** Wheel zoom and drag pan for an SVG, kept as a viewBox signal. A drag shorter than 4 px is a click. */
export class PanZoom {
  readonly viewBox = signal<ViewBox>([0, 0, 100, 100]);
  private home: ViewBox = [0, 0, 100, 100];
  private drag: { x: number; y: number; box: ViewBox; moved: boolean } | null = null;
  /** True right after a drag, so the click that ends it is ignored. */
  dragged = false;

  reset(box?: ViewBox): void {
    if (box) this.home = box;
    this.viewBox.set([...this.home]);
  }

  attr(): string {
    return this.viewBox().join(' ');
  }

  wheel(event: WheelEvent, svg: SVGSVGElement): void {
    event.preventDefault();
    const [x, y, w, h] = this.viewBox();
    const factor = Math.exp(Math.sign(event.deltaY) * 0.15);
    const p = this.toSvg(event, svg);
    const nw = Math.min(Math.max(w * factor, this.home[2] / 40), this.home[2] * 4);
    const nh = (nw / w) * h;
    this.viewBox.set([p.x - ((p.x - x) * nw) / w, p.y - ((p.y - y) * nh) / h, nw, nh]);
  }

  down(event: PointerEvent): void {
    if (event.button !== 0) return;
    this.drag = { x: event.clientX, y: event.clientY, box: this.viewBox(), moved: false };
    this.dragged = false;
  }

  move(event: PointerEvent, svg: SVGSVGElement): void {
    if (!this.drag) return;
    const dx = event.clientX - this.drag.x;
    const dy = event.clientY - this.drag.y;
    if (!this.drag.moved && Math.hypot(dx, dy) < 4) return;
    this.drag.moved = true;
    const rect = svg.getBoundingClientRect();
    const [x, y, w, h] = this.drag.box;
    const scale = Math.max(w / rect.width, h / rect.height);
    this.viewBox.set([x - dx * scale, y - dy * scale, w, h]);
  }

  up(): void {
    this.dragged = !!this.drag?.moved;
    this.drag = null;
  }

  private toSvg(event: MouseEvent, svg: SVGSVGElement): { x: number; y: number } {
    const matrix = svg.getScreenCTM();
    if (!matrix) return { x: 0, y: 0 };
    const p = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    return { x: p.x, y: p.y };
  }
}
