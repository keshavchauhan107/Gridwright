import { describe, expect, it } from 'vitest';

import type { UiAction, VoiceDecision } from '../../core/models';
import { VoiceMode, VoiceTarget, applyDecision, chatFallback, typesIntoDraft } from './voice-decision';
import { groupCommands, parseCommands } from './voice-help.component';

/** A recording fake of everything a decision can act on. */
class FakeTarget implements VoiceTarget {
  calls: string[] = [];
  actions: UiAction[][] = [];
  notices: { text: string; tone: string }[] = [];
  answers: { text: string; asked: string }[] = [];
  sent: { text: string; model: string | null }[] = [];
  dictated: string[] = [];
  busy = false;
  running = false;
  pending = 0;
  spoken = false;

  applyActions(actions: UiAction[]): void {
    this.actions.push(actions);
    this.calls.push('applyActions');
  }
  notify(text: string, tone: 'info' | 'error' | 'success'): void {
    this.notices.push({ text, tone });
  }
  answer(text: string, asked: string): void {
    this.answers.push({ text, asked });
  }
  chatBusy(): boolean {
    return this.busy;
  }
  sendChat(text: string, model: string | null): void {
    this.sent.push({ text, model });
  }
  stopListening(): void {
    this.calls.push('stop');
  }
  cancelTurn(): boolean {
    this.calls.push('cancel');
    return this.running;
  }
  decideApproval(approve: boolean): boolean {
    this.calls.push(approve ? 'approve' : 'reject');
    if (!this.pending) return false;
    this.pending--;
    return true;
  }
  setMode(mode: VoiceMode): void {
    this.calls.push(`mode:${mode}`);
  }
  newChat(): void {
    this.calls.push('newChat');
  }
  openHelp(): void {
    this.calls.push('help');
  }
  speakReplies(on: boolean): void {
    this.calls.push(on ? 'aloud' : 'silent');
  }
  repeatReply(): boolean {
    this.calls.push('repeat');
    return this.spoken;
  }
  dictate(text: string): void {
    this.dictated.push(text);
  }
}

const decision = (over: Partial<VoiceDecision>): VoiceDecision => ({ kind: 'none', text: '', ...over });

describe('applyDecision (docs/voice-control.md §6)', () => {
  it('ui: applies the actions and confirms with a toast', () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'set_view', view: 'schematic' }];
    const label = applyDecision(decision({ kind: 'ui', text: 'switch to schematic', actions, say: 'Schematic view' }), 'command', t);
    expect(t.actions).toEqual([actions]);
    expect(t.notices).toEqual([{ text: 'Schematic view', tone: 'success' }]);
    expect(label).toBe('Schematic view');
    expect(applyDecision(decision({ kind: 'ui', text: 'zoom', actions: [] }), 'command', t)).toBeNull(); // nothing to do
  });

  it('chat: sends the normalised text with the decision model, else the user choice', () => {
    const t = new FakeTarget();
    applyDecision(decision({ kind: 'chat', text: 'run a load flow', chat_text: 'Run a load flow on F1', model: 'builtin::planner' }), 'command', t);
    applyDecision(decision({ kind: 'chat', tier: 3, text: 'how many feeders are there', chat_text: null, model: null }), 'command', t);
    expect(t.sent).toEqual([
      { text: 'Run a load flow on F1', model: 'builtin::planner' },
      { text: 'how many feeders are there', model: null },
    ]);
  });

  it('chat from the voice agent (tier 4): its actions apply first, then the planning request is sent', () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'focus_feeder', feeder: 'F1' }];
    const label = applyDecision(
      decision({ kind: 'chat', tier: 4, text: 'open feeder one and run a load flow', actions, chat_text: 'Run a load flow on feeder F1', say: 'Opening Feeder One' }),
      'command',
      t,
    );
    expect(t.actions).toEqual([actions]);
    expect(t.sent).toEqual([{ text: 'Run a load flow on feeder F1', model: null }]);
    expect(label).toBe('Opening Feeder One');
  });

  it('ui already applied (the agent answered before the transcript): labelled, not done again', () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'zoom', zoom: 'in' }];
    expect(applyDecision(decision({ kind: 'ui', tier: 4, text: 'a bit closer', actions, say: 'Zoomed in', applied: true }), 'command', t)).toBe('Zoomed in');
    expect(t.actions).toEqual([]);
    expect(t.notices).toEqual([]);
  });

  it('an answer is shown as one, not as a notice, whatever else is done and in either mode', () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'select_elements', ids: ['line:S3'] }];
    const asked = decision({ kind: 'none', tier: 4, text: 'how many fuses are there', say: '3 fuses', is_answer: true });
    expect(applyDecision(asked, 'command', t)).toBeNull();
    expect(applyDecision(asked, 'dictate', t)).toBeNull();
    expect(t.answers).toEqual([asked, asked].map((d) => ({ text: d.say, asked: d.text })));
    const both = decision({ kind: 'ui', tier: 4, text: 'select the longest line, how long is it', actions, say: 'S3 is 290 m long', is_answer: true });
    expect(applyDecision(both, 'command', t)).toBeNull(); // the label would only repeat it
    expect(applyDecision({ ...both, applied: true }, 'command', t)).toBeNull();
    expect(t.actions).toEqual([actions]);
    expect(t.answers).toHaveLength(4);
    expect(t.notices).toEqual([]);
  });

  it("the app's voice is switched along with anything else, unless the words are not sure", () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'zoom', zoom: 'in' }];
    const both = decision({ kind: 'ui', tier: 4, text: 'zoom in and be quiet', actions, control: 'speak_off', say: 'Zoomed in · Replies are silent' });
    expect(applyDecision(both, 'command', t)).toBe('Zoomed in · Replies are silent');
    expect(t.calls).toEqual(['silent', 'applyActions']);
    expect(t.actions).toEqual([actions]);
    const unsure = decision({ tier: 4, text: 'be quiet', control: 'speak_off', say: 'Did you say "be quiet"?', low_confidence: true });
    expect(applyDecision(unsure, 'command', t)).toBeNull();
    expect(t.calls).toEqual(['silent', 'applyActions']);
  });

  it('an edit that could not be stored: an error, and the feeder as it is', () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'network_changed', feeder: 'F1', ids: [] }];
    const failed = decision({ kind: 'ui', tier: 4, text: 'add a line', actions, say: 'Someone else changed the feeder', failed: true });
    expect(applyDecision(failed, 'command', t)).toBeNull(); // nothing was recognised and done
    expect(t.notices).toEqual([{ text: 'Someone else changed the feeder', tone: 'error' }]);
    expect(t.actions).toEqual([actions]);
    applyDecision(decision({ kind: 'none', text: 'zoom in', say: 'No answer', failed: true }), 'command', t);
    expect(t.notices.pop()).toEqual({ text: 'No answer', tone: 'error' });
  });

  it('an edit that is stored is shown even if dictation was switched on in the meantime', () => {
    const t = new FakeTarget();
    const actions: UiAction[] = [{ type: 'network_changed', feeder: 'F1', ids: ['line:L1'] }];
    const drawn = decision({ kind: 'ui', tier: 4, text: 'add a line', actions, say: 'Added a line' });
    expect(typesIntoDraft(drawn, 'dictate')).toBe(false);
    expect(applyDecision(drawn, 'dictate', t)).toBe('Added a line');
    expect(t.actions).toEqual([actions]);
    expect(t.dictated).toEqual([]);
  });

  it('chat: does not send while the assistant is answering', () => {
    const t = new FakeTarget();
    t.busy = true;
    expect(applyDecision(decision({ kind: 'chat', text: 'validate it', chat_text: 'Validate F1' }), 'command', t)).toBeNull();
    expect(t.sent).toEqual([]);
    expect(t.notices[0].tone).toBe('info');
  });

  it('control: stop, cancel, approvals, modes, new chat and help', () => {
    const t = new FakeTarget();
    const control = (c: VoiceDecision['control']) => applyDecision(decision({ kind: 'control', control: c, text: String(c) }), 'command', t);
    expect(control('stop')).toBe('Stopped listening');
    expect(control('cancel')).toBeNull(); // nothing running
    t.running = true;
    expect(control('cancel')).toBe('Cancelled');
    expect(control('confirm')).toBeNull(); // nothing pending
    t.pending = 2;
    expect(control('confirm')).toBe('Approved');
    expect(control('reject')).toBe('Rejected');
    expect(control('dictate_on')).toBe('Dictation on');
    expect(control('dictate_off')).toBe('Dictation off');
    expect(control('new_chat')).toBe('New chat');
    expect(control('help')).toBe('What can I say?');
    expect(t.calls).toEqual(['stop', 'cancel', 'cancel', 'approve', 'approve', 'reject', 'mode:dictate', 'mode:command', 'newChat', 'help']);
    expect(t.notices.map((n) => n.text)).toEqual(['Nothing is running to cancel', 'No action is waiting for your approval']);
  });

  it('dictate: a dictate decision adds its text to the draft without sending', () => {
    const t = new FakeTarget();
    applyDecision(decision({ kind: 'dictate', text: 'type hello world', slots: { text: 'hello world' } }), 'command', t);
    applyDecision(decision({ kind: 'dictate', text: 'note this' }), 'command', t);
    expect(t.dictated).toEqual(['hello world', 'note this']);
    expect(t.sent).toEqual([]);
  });

  it('dictate mode: everything said is typed, except stop dictation and stop listening', () => {
    const t = new FakeTarget();
    applyDecision(decision({ kind: 'ui', text: 'switch to schematic', actions: [{ type: 'set_view', view: 'schematic' }] }), 'dictate', t);
    applyDecision(decision({ kind: 'chat', text: 'run a load flow', chat_text: 'Run a load flow on F1' }), 'dictate', t);
    applyDecision(decision({ kind: 'control', control: 'confirm', text: 'yes' }), 'dictate', t);
    applyDecision(decision({ kind: 'none', text: 'uh' }), 'dictate', t);
    expect(t.dictated).toEqual(['switch to schematic', 'run a load flow', 'yes']);
    expect(t.actions).toEqual([]);
    expect(t.sent).toEqual([]);
    applyDecision(decision({ kind: 'control', control: 'dictate_off', text: 'stop dictation' }), 'dictate', t);
    applyDecision(decision({ kind: 'control', control: 'stop', text: 'stop listening' }), 'dictate', t);
    expect(t.calls).toEqual(['mode:command', 'stop']);
  });

  it('none without a say (noise): ignored', () => {
    const t = new FakeTarget();
    expect(applyDecision(decision({ kind: 'none', text: 'uh' }), 'command', t)).toBeNull();
    expect(t.calls).toEqual([]);
    expect(t.notices).toEqual([]);
    expect(t.sent).toEqual([]);
    expect(t.dictated).toEqual([]);
  });

  it('none with a say (an unreliable transcript, low_confidence): an info toast and nothing else, in either mode', () => {
    const t = new FakeTarget();
    t.pending = 1;
    // the backend's confidence gate turned a control.confirm into this; command_id and control stay filled
    const unsure = decision({ kind: 'none', text: 'yes', say: 'Did you say "yes"?', low_confidence: true, command_id: 'control.confirm', control: 'confirm' });
    expect(applyDecision(unsure, 'command', t)).toBeNull();
    expect(applyDecision(unsure, 'dictate', t)).toBeNull();
    expect(t.notices).toEqual([{ text: 'Did you say "yes"?', tone: 'info' }, { text: 'Did you say "yes"?', tone: 'info' }]);
    expect(t.calls).toEqual([]); // the pending approval was not decided
    expect(t.pending).toBe(1);
    expect(t.dictated).toEqual([]); // and nothing was typed
    expect(t.sent).toEqual([]);
    // a chat that was gated the same way
    applyDecision(decision({ kind: 'none', text: 'you', say: 'Did you say "you"?', low_confidence: true, chat_text: 'you' }), 'command', t);
    expect(t.sent).toEqual([]);
    expect(t.notices).toHaveLength(3);
  });

  it('typesIntoDraft: what would be written into the composer', () => {
    const chat = decision({ kind: 'chat', text: 'hello there', chat_text: 'hello there' });
    expect(typesIntoDraft(chat, 'dictate')).toBe(true);
    expect(typesIntoDraft(decision({ kind: 'ui', text: 'zoom in', actions: [{ type: 'zoom', zoom: 'in' }] }), 'dictate')).toBe(true);
    expect(typesIntoDraft(decision({ kind: 'control', control: 'confirm', text: 'yes' }), 'dictate')).toBe(true);
    expect(typesIntoDraft(decision({ kind: 'control', control: 'dictate_off', text: 'stop dictation' }), 'dictate')).toBe(false);
    expect(typesIntoDraft(decision({ kind: 'control', control: 'stop', text: 'stop listening' }), 'dictate')).toBe(false);
    expect(typesIntoDraft(decision({ kind: 'none', text: 'uh' }), 'dictate')).toBe(false);
    expect(typesIntoDraft(decision({ kind: 'dictate', text: 'type hello', slots: { text: 'hello' } }), 'command')).toBe(true);
    expect(typesIntoDraft(chat, 'command')).toBe(false);
  });

  it('chatFallback forwards unrouted text to the assistant', () => {
    expect(chatFallback(' show feeders ')).toEqual({ kind: 'chat', tier: 3, text: 'show feeders', normalised: 'show feeders', chat_text: 'show feeders', model: null });
    expect(chatFallback('  ').kind).toBe('none');
  });
});

describe('groupCommands', () => {
  it('gives every command of a section its turn, at most eight examples', () => {
    const many = (id: string, n: number) => ({ id, examples: Array.from({ length: n }, (_, i) => `${id} ${i}`) });
    const groups = groupCommands([many('panel.open', 9), many('zoom.in', 1), many('panel.close', 2), many('selection.clear', 1)]);
    expect(groups).toEqual([
      { title: 'Panels', examples: ['panel.open 0', 'panel.close 0', 'panel.open 1', 'panel.close 1', 'panel.open 2', 'panel.open 3',
        'panel.open 4', 'panel.open 5'] },
      { title: 'Map', examples: ['zoom.in 0', 'selection.clear 0'] },
    ]);
  });
});

describe('parseCommands', () => {
  it('reads the help list from {commands} or a list, skipping entries without examples', () => {
    const body = { commands: [{ id: 'view.schematic', kind: 'ui', examples: ['switch to schematic', ''] }, { id: 'x', examples: [] }, null] };
    expect(parseCommands(body)).toEqual([{ id: 'view.schematic', kind: 'ui', examples: ['switch to schematic'], say: null }]);
    expect(parseCommands([{ id: 'control.stop', examples: ['stop listening'], say: 'Stopped' }])).toEqual([
      { id: 'control.stop', kind: undefined, examples: ['stop listening'], say: 'Stopped' },
    ]);
    expect(parseCommands('nope')).toEqual([]);
  });
});
