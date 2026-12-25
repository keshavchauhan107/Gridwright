import { HttpClient } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';
import { describe, expect, it } from 'vitest';

import { ApiService } from '../../core/api.service';
import { VoiceService, VoiceStatus, fallbackNotice } from './voice.service';

describe('fallbackNotice (GET /voice/status error, stream errors before ready; docs/voice-control.md §7.1)', () => {
  it('names the known reasons', () => {
    expect(fallbackNotice('loading')).toBe('Gridwright Voice is loading the speech model; using browser speech for now');
    expect(fallbackNotice('unauthorised')).toBe("Gridwright Voice rejected the app's API key; using browser speech");
    expect(fallbackNotice('busy')).toBe('Gridwright Voice is busy with other sessions; using browser speech');
    expect(fallbackNotice('Unauthorised ')).toBe("Gridwright Voice rejected the app's API key; using browser speech");
  });

  it('shows another code or the server message, else the generic text', () => {
    expect(fallbackNotice('model_error')).toBe('Gridwright Voice is not available (model_error); using browser speech');
    expect(fallbackNotice('engine_unavailable', 'The Gridwright Voice stream closed (1008 unauthorised).')).toBe(
      'The Gridwright Voice stream closed (1008 unauthorised); using browser speech',
    );
    expect(fallbackNotice('Gridwright Voice reported: out of memory')).toBe('Gridwright Voice reported: out of memory; using browser speech');
    expect(fallbackNotice()).toBe('Gridwright Voice is not available; using browser speech');
    expect(fallbackNotice(null, '  ')).toBe('Gridwright Voice is not available; using browser speech');
  });
});

describe('VoiceService.loadStatus', () => {
  function service(status: VoiceStatus): VoiceService {
    TestBed.resetTestingModule();
    TestBed.configureTestingModule({
      providers: [{ provide: ApiService, useValue: {} }, { provide: HttpClient, useValue: { get: () => of(status) } }],
    });
    return TestBed.inject(VoiceService);
  }

  it('keeps the status, including why the engine is browser', async () => {
    const voice = service({ engine: 'browser', configured: true, reachable: true, error: 'loading' });
    await voice.statusReady;
    expect(voice.engine()).toBe('browser');
    expect(voice.status()).toEqual({ engine: 'browser', configured: true, reachable: true, error: 'loading' });
    expect(voice.finishing()).toBe(false); // no controller loaded yet
  });
});
