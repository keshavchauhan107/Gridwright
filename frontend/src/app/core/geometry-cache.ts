import { FeatureCollection, View } from './models';

/** Feeders as drawn, per view, so switching Map / Schematic back and forth is instant. The least recently used go first. */
export class GeometryCache {
  private readonly kept = new Map<string, Promise<FeatureCollection>>();

  constructor(private readonly load: (code: string, view: View) => Promise<FeatureCollection>, private readonly limit: number) {}

  /** Asked for once, also when several ask while the answer is on its way. */
  get(code: string, view: View): Promise<FeatureCollection> {
    const key = `${code}|${view}`;
    const found = this.kept.get(key) ?? this.load(code, view);
    this.kept.delete(key); // to the end
    this.kept.set(key, found);
    while (this.kept.size > this.limit) this.kept.delete(this.kept.keys().next().value!);
    found.catch(() => this.kept.get(key) === found && this.kept.delete(key));
    return found;
  }

  /** The network of a feeder changed: its drawings are asked for again. */
  forget(code: string, view?: View): void {
    for (const key of [...this.kept.keys()]) if (key.startsWith(`${code}|`) && (!view || key === `${code}|${view}`)) this.kept.delete(key);
  }

  clear(): void {
    this.kept.clear();
  }
}
