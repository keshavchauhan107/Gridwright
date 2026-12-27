import { join } from '../chat/composer/voice-input';
import type { VoiceComposer } from './voice.service';

/**
 * Dictation written into the composer live (decision of 2026-11-13: the words appear in the message as they are
 * spoken). The draft is `base` (what was there before) + the phrases that settled but whose decision is still being
 * fetched (`held`; browser engine: POST /voice/route) + the words in progress (`live`: browser interim results or Grid
 * Voice partials). A decision that types the phrase replaces its held or live words with the typed text; a control,
 * a stale final or noise removes them. When the user edits the draft meanwhile, their text wins.
 */
export class LiveDraft {
  private base = '';
  private held: string[] = [];
  private live = '';
  /** The utterance the live words belong to (Gridwright Voice), so another utterance's final leaves them alone. */
  private liveId: string | undefined;
  /** The draft as last written here; null when nothing of ours is shown (the whole draft is then the base). */
  private shown: string | null = null;

  constructor(private readonly composer: () => Pick<VoiceComposer, 'draft' | 'setDraft'> | null) {}

  /** Words in progress; empty removes them. */
  interim(words: string, id?: string): void {
    if (!this.sync()) return;
    this.live = words.trim();
    this.liveId = this.live ? id : undefined;
    this.write();
  }

  /** A phrase settled and is being routed: it stays shown, in place of its live words, until its decision arrives. */
  hold(phrase: string): void {
    if (!this.sync()) return;
    const text = phrase.trim();
    if (!text) return;
    this.held.push(text);
    this.live = ''; // the browser's remaining in-progress words follow through interim()
    this.liveId = undefined;
    this.write();
  }

  /** The decision typed `text` for `phrase`: it replaces the phrase's held or live words, or is added at the end. */
  settle(text: string, phrase: string, id?: string): void {
    if (!this.sync()) return;
    this.take(phrase, id);
    this.base = join(this.base, text.trim());
    this.write(true);
  }

  /** The phrase is not typed (a control, a stale final, noise): its held or live words go. */
  drop(phrase: string, id?: string): void {
    if (!this.sync()) return;
    if (this.take(phrase, id)) this.write();
  }

  /** Dictation stopped: words still in progress stay in the draft as typed text (held phrases await their decision). */
  keep(): void {
    if (!this.sync()) return;
    this.base = join(this.base, this.live);
    this.live = '';
    this.liveId = undefined;
    if (!this.held.length) this.shown = null;
  }

  /** The message was sent (the composer empties the draft itself): forget everything without writing. */
  reset(): void {
    this.held = [];
    this.live = '';
    this.liveId = undefined;
    this.shown = null;
  }

  /** Remove the held or live words of `phrase`; true when some were shown. */
  private take(phrase: string, id?: string): boolean {
    const i = this.held.indexOf(phrase.trim());
    if (i >= 0) {
      this.held.splice(i, 1);
      return true;
    }
    if (this.live && (id === undefined || id === this.liveId)) {
      this.live = '';
      this.liveId = undefined;
      return true;
    }
    return false;
  }

  /** Start from the draft as it is now; false when no composer is attached. */
  private sync(): boolean {
    const composer = this.composer();
    if (!composer) return false;
    const current = composer.draft();
    if (this.shown === null) {
      this.base = current;
    } else if (current !== this.shown) {
      // the user edited the draft while our words were shown
      const ours = [...this.held, this.live].reduce(join, '');
      if (ours && current.endsWith(ours)) {
        this.base = current.slice(0, current.length - ours.length); // they edited before our words: keep showing them
      } else {
        this.base = current; // they edited our words: those are theirs now
        this.held = [];
        this.live = '';
        this.liveId = undefined;
        this.shown = null;
      }
    }
    return true;
  }

  private write(always = false): void {
    const composer = this.composer();
    if (!composer) return;
    const ours = this.held.length > 0 || this.live !== '';
    if (!ours && this.shown === null && !always) return; // nothing shown, nothing to show
    const text = [this.base, ...this.held, this.live].reduce(join);
    this.shown = ours ? text : null;
    composer.setDraft(text);
  }
}
