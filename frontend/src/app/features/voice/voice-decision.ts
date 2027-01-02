import type { UiAction, VoiceDecision } from '../../core/models';

export type VoiceMode = 'command' | 'dictate';

/** What a decision can act on (VoiceService wires it to the store, the chat and itself; tests pass fakes). */
export interface VoiceTarget {
  applyActions(actions: UiAction[]): unknown;
  notify(text: string, tone: 'info' | 'error' | 'success'): void;
  /** Show the answer to a question; it stays longer than a notice. `asked`: the question as it was heard. */
  answer(text: string, asked: string): void;
  /** A chat turn is running (a new message would be dropped). */
  chatBusy(): boolean;
  /** Send a chat message; `model` overrides the composer's choice for this message only. */
  sendChat(text: string, model: string | null): void;
  stopListening(): void;
  /** Cancel the running chat turn, and what is being read aloud; false when there was neither. */
  cancelTurn(): boolean;
  /** Approve or reject the oldest pending approval; false when none is waiting. */
  decideApproval(approve: boolean): boolean;
  setMode(mode: VoiceMode): void;
  newChat(): void;
  openHelp(): void;
  /** Read the replies aloud from now on, or not. */
  speakReplies(on: boolean): void;
  /** Read the last reply once more; false when there was none. */
  repeatReply(): boolean;
  /** Add text to the composer's draft without sending it. */
  dictate(text: string): void;
}

/** Controls that still work in dictate mode (everything else said is dictated). */
const DICTATE_CONTROLS = new Set(['dictate_off', 'stop']);

/** What is asked of the app's own voice; it may come along with anything else ("zoom in and be quiet"). */
const OWN_VOICE = new Set(['speak_on', 'speak_off', 'repeat']);

/** A control that is carried out even in dictate mode ("stop dictation", "stop listening"). */
function isDictateControl(decision: VoiceDecision): boolean {
  return decision.kind === 'control' && DICTATE_CONTROLS.has(decision.control ?? '');
}

/** The voice agent changed the network: the words were said in command mode, just before dictation was switched on. */
function isStored(decision: VoiceDecision): boolean {
  return !!decision.actions?.some((a) => a.type === 'network_changed');
}

/**
 * True when carrying out the decision in this mode would write into the composer's draft: in dictate mode anything
 * but "stop dictation" / "stop listening" (and noise), in command mode a `dictate` decision ("type hello").
 */
export function typesIntoDraft(decision: VoiceDecision, mode: VoiceMode): boolean {
  if (mode === 'dictate') return decision.kind !== 'none' && !isDictateControl(decision) && !isStored(decision);
  return decision.kind === 'dictate';
}

/**
 * Carry out a voice decision (docs/voice-control.md §3 and §6). Returns the label to show as recognised
 * ("Schematic view"), or null when nothing was done. In dictate mode the transcript goes into the draft, except
 * "stop dictation" and "stop listening". A `none` decision with a `say` (an unreliable transcript: 'Did you say
 * "..."?') is only shown as an info toast, in either mode. An edit of the network is stored already when its decision
 * arrives, so it is shown in either mode too, and so is the answer to a question.
 */
export function applyDecision(decision: VoiceDecision, mode: VoiceMode, target: VoiceTarget): string | null {
  const heard = (decision.text ?? '').trim();
  const say = decision.say?.trim() ?? '';
  const answers = !!decision.is_answer && !!say;
  if (answers) target.answer(say, heard);
  if (decision.kind !== 'control' && !decision.low_confidence && OWN_VOICE.has(decision.control ?? '')) control(decision, target);
  if (decision.kind === 'none') {
    if (say && !answers) target.notify(say, decision.failed ? 'error' : 'info');
    return null;
  }
  if (mode === 'dictate' && !isDictateControl(decision) && !isStored(decision)) {
    if (!heard) return null;
    target.dictate(heard);
    return null;
  }
  switch (decision.kind) {
    case 'ui': {
      const actions = decision.actions ?? [];
      if (!actions.length) return null;
      const done = answers ? '' : say || heard; // an answer is on screen already
      if (decision.applied) return done || null; // done from the `agent` event already
      // before the actions: a notice they raise themselves wins
      if (done) target.notify(done, decision.failed ? 'error' : 'success');
      void target.applyActions(actions);
      return decision.failed ? null : done || null;
    }
    case 'chat': {
      const text = (decision.chat_text ?? '').trim() || heard;
      if (!text) return null;
      // the voice agent (tier 4) may show something first ("open feeder X and run a load flow")
      const actions = decision.actions ?? [];
      if (actions.length) void target.applyActions(actions);
      if (target.chatBusy()) {
        target.notify('The assistant is still answering. Say "cancel" to stop it, then try again.', 'info');
        return null;
      }
      target.sendChat(text, decision.model || null);
      return say || text;
    }
    case 'control':
      return control(decision, target);
    case 'dictate': {
      const slot = decision.slots?.['text'];
      const text = (typeof slot === 'string' && slot.trim()) || heard;
      if (text) target.dictate(text);
      return null;
    }
    default:
      return null;
  }
}

function control(decision: VoiceDecision, target: VoiceTarget): string | null {
  const say = decision.say?.trim();
  switch (decision.control) {
    case 'stop':
      target.stopListening();
      return say || 'Stopped listening';
    case 'cancel':
      if (!target.cancelTurn()) {
        target.notify('Nothing is running to cancel', 'info');
        return null;
      }
      return say || 'Cancelled';
    case 'confirm':
    case 'reject': {
      const approve = decision.control === 'confirm';
      if (!target.decideApproval(approve)) {
        target.notify('No action is waiting for your approval', 'info');
        return null;
      }
      return say || (approve ? 'Approved' : 'Rejected');
    }
    case 'dictate_on':
      target.setMode('dictate');
      return say || 'Dictation on';
    case 'dictate_off':
      target.setMode('command');
      return say || 'Dictation off';
    case 'new_chat':
      target.newChat();
      return say || 'New chat';
    case 'help':
      target.openHelp();
      return say || 'What can I say?';
    case 'speak_on':
    case 'speak_off':
      target.speakReplies(decision.control === 'speak_on');
      return say || (decision.control === 'speak_on' ? 'Replies are read aloud' : 'Replies are silent');
    case 'repeat':
      if (!target.repeatReply()) {
        target.notify('There is nothing to repeat yet', 'info');
        return null;
      }
      return say || 'Once more';
    default:
      return null;
  }
}

/** The decision for a transcript the router could not be asked about: the assistant gets it (tier 3). */
export function chatFallback(text: string): VoiceDecision {
  const t = text.trim();
  return t ? { kind: 'chat', tier: 3, text: t, normalised: t, chat_text: t, model: null } : { kind: 'none', text: '' };
}
