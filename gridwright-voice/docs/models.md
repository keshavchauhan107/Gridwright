# Models

Which models Gridwright Voice runs, how to get them, and how they performed on this machine. The binding choice is the
design's section 8 (`../../docs/voice-control.md`).

## 1. The choice

| Role | Model | Why |
|---|---|---|
| Speech-to-text | **Whisper via faster-whisper (CTranslate2)**. `GRIDWRIGHT_VOICE_MODEL=auto` → `large-v3-turbo` float16 on CUDA, `small` int8 on CPU | Multilingual (English, Hindi, Hinglish in one model), robust to accents, takes a vocabulary prompt; CTranslate2 int8 is the fastest mature CPU runtime with Windows wheels. MIT. |
| Speech detection | **Silero VAD v6** (ONNX, bundled with faster-whisper, run by onnxruntime); energy detector as fallback | Ends utterances on pauses, ignores most noise; ~0.1 ms per 32 ms frame; no download. MIT. |
| End of a turn | **Smart Turn v3.2** (ONNX int8, 8.7 MB) | Hears whether a pause is the end or a breath. BSD-2. Section 7. |
| Text-to-speech | **Supertonic 3** (ONNX, 0.4 GB) | Clear and faster than real time on a laptop's processor, 31 languages, ten voices, 44.1 kHz. Code MIT, weights OpenRAIL-M. Section 8. |

No language model runs here: understanding is the main app's job (catalogue first, then its agents).

## 2. Whisper sizes

| Model | Parameters | Download (CTranslate2) | Languages | Notes |
|---|---|---|---|---|
| `tiny` | 39 M | 78 MB (measured) | multilingual | Fastest; weakest on names and accents |
| `base` | 74 M | 148 MB (measured) | multilingual | |
| `small` | 244 M | 486 MB (measured) | multilingual | **CPU default** (`auto`) |
| `medium` | 769 M | ~1.5 GB | multilingual | Allowed; too slow for commands on a laptop CPU |
| `large-v3` | 1550 M | ~3.1 GB | multilingual | GPU only in practice |
| `large-v3-turbo` | 809 M | ~1.6 GB | multilingual | **CUDA default** (`auto`): large-v3's encoder with 4 decoder layers, near large-v3 accuracy at several times the speed |
| `distil-large-v3` | 756 M | ~1.5 GB | **English only** | Allowed by the design; do not use with `GRIDWRIGHT_VOICE_LANGUAGE=hi` or `auto` |

`.en` variants (`tiny.en`, `base.en`, `small.en`) are English-only and not used: Hindi is a requirement.

## 3. CPU and CUDA

| | CPU | CUDA |
|---|---|---|
| `compute_type` (`auto`) | `int8` | `float16` |
| Default model (`auto`) | `small` | `large-v3-turbo` |
| Threads | `GRIDWRIGHT_VOICE_CPU_THREADS` (0 = one per core, at most 8; section 6) | n/a |
| Needs | nothing beyond the `stt` extra | an NVIDIA GPU with CUDA 12 and cuDNN 9 libraries on the path (CTranslate2 4.x) |
| On this machine | the tested path | **not available** (no NVIDIA GPU) |

Whisper always encodes a 30 s window, so one call costs about the same for a 1 s command as for a 10 s sentence;
latency is set by the model and the hardware, not by the utterance.

## 4. Getting models

```
uv run gridwright-voice models pull small        # into GRIDWRIGHT_VOICE_MODELS_DIR (default ~/.cache/gridvoice-models)
uv run gridwright-voice models list              # what auto picks here, what is downloaded
uv run gridwright-voice check                    # loads it and runs a test transcription
```

Downloads come from Hugging Face (`Systran/faster-whisper-*`, `mobiuslabsgmbh/faster-whisper-large-v3-turbo`) with
telemetry off. The "unauthenticated requests" warning is harmless (no token is needed). With `GRIDWRIGHT_VOICE_PRELOAD=true`
a missing model is downloaded at startup.

Loading looks in `GRIDWRIGHT_VOICE_MODELS_DIR` first (`local_files_only`): a model that is there, with `model.bin`,
`config.json` and `tokenizer.json`, loads without any request to huggingface.co, and the `model_loaded` log line says
`source=cache` (`download` when it was fetched just now, `path` for a model directory given in `GRIDWRIGHT_VOICE_MODEL`).
Before this, every start asked the hub for the current revision even with the files on disk, and an offline machine
waited for that request to fail. A snapshot missing one of the three files (an interrupted download) counts as
missing and is completed. `gridwright-voice models pull` always asks the hub, so it refreshes or completes a model; `check`
prints whether the files were found locally before it loads them. Offline machines: copy the models folder, or set
`GRIDWRIGHT_VOICE_MODEL` to the path of a CTranslate2 model directory.

## 5. Decoding settings, and why

| Setting | Value | Why |
|---|---|---|
| Temperature | 0, no fallback | The fallback re-decodes low-confidence audio up to 3 more times: one command went from 2.2 s to 4.5 s. Confidence goes to the main app as `avg_logprob` and `no_speech_prob` instead. |
| Passes | a quick one (greedy); a final whose `avg_logprob` is under −0.35 (`stt.UNSURE`) is decoded once more with a beam of 5 (`GRIDWRIGHT_VOICE_BEAM_SIZE`; 1 = never), a single word (at most 1.2 s, `stt.WORD_S`) without the client's hints; partials are always quick | The quick pass knows when it is guessing, and what it guesses then comes from the hint: see "The second pass" below |
| Shortest speech | 120 ms (`GRIDWRIGHT_VOICE_MIN_SPEECH_MS`) | A "no" is 220–320 ms of speech in a recording, and 190–260 ms after a browser's noise suppression. With 200 ms, the setting until 2026-12-27, one of 30 short commands played through Chrome's microphone was lost (a "no"); with 120 ms none, and synthetic clicks, knocks, typing, beeps, hiss and breath still start nothing |
| `condition_on_previous_text` | off | Each utterance is a separate command; carrying text over makes Whisper repeat the last one |
| `max_new_tokens` | 24 + 25 per second of audio, at most what the vocabulary hint leaves of Whisper's 448 | `base` can fall into a repetition loop on a very short command ("zoom in, zoom in, …", 500 characters): 6–19 s for one second of speech, and every later utterance waits. Bounded, it takes about a second, and `without_loop` cuts the text to one phrase when it has more words than can be said in the clip |
| Whisper's own VAD | off | The stream is already cut by Silero |
| `initial_prompt`, `hotwords` | from the client's `start` (or the upload form) | The vocabulary bias; see the measurements below |

## 6. Measurements (2026-12-20)

Setup: Intel Core i5-1235U (10 cores, 12 threads), Windows 11, no GPU, on AC power, Balanced plan. CTranslate2
4.9.4, int8, 8 threads. Speech: 10 commands synthesised with Windows SAPI ("Microsoft David Desktop", US English),
16 kHz mono, 1.5–3.1 s each (`tools/make_samples.ps1`). Vocabulary bias: `tools/vocabulary.py`, the catalogue's
vocabulary plus "Ashbrook" and one generic sentence, deliberately without the test sentences. "20%" counts as
"twenty percent" (the main app's normaliser has to map it).

### Accuracy, file transcription (`gridwright-voice bench`)

| Model | Without bias | With bias |
|---|---|---|
| `small` | 8/10 | **10/10** |
| `base` | 7/10 | **10/10** |
| `tiny` | 7/10 | **10/10** |

Errors without the bias: every model wrote "buzz bar" (or "buzzbar") for "busbar"; `base` heard "begwantper" and
`tiny` "Big One for" for "Ashbrook"; `small` and `tiny` heard "at a" for "add a". With the bias all of these were
right in file mode.

### Streaming, end to end (`gridwright-voice serve` + `tools/smoke_stream.py`)

Real-time 40 ms PCM frames over `WS /v1/stream`, Silero VAD, defaults (`silence_ms` 500, `partial_interval_ms`
600), with the bias. "Speech end → final" is from the end of speech in the clip to the arrival of the final, i.e.
what the user waits after they stop talking.

| Model | Correct | Speech end → final, median (min–max) | Service `latency_ms`, median | Partials |
|---|---|---|---|---|
| `small` (CPU default) | 9/10 (`add a` → "At a") | **2960 ms** (2849–3052) | 2334 ms | none: the engine (~2.3 s) is slower than the 600 ms interval, so they are skipped |
| `base` | 10/10 | **1328 ms** (1264–1429) | 722 ms | none (~0.69 s per call > 600 ms) |
| `tiny` | 10/10 | **999 ms** (929–1173) | 382 ms | 1–3 per command, e.g. "What if load?" → "What if load grows by" → "What if load grows by 20%" |

Silero cut every clip into exactly one utterance (one `final` per clip, none split or lost). The events of a real
engine with Silero are validated against the contract in `tests/test_real_model.py`. The ~600 ms between the service's `latency_ms` and what the user waits is the 500 ms of silence that ends
an utterance plus up to one 40 ms frame and the VAD's 32 ms frames.

### Inference time per call

| Model | Quiet machine | Same machine under load (OneDrive sync, other jobs, thermal throttling) |
|---|---|---|
| `tiny` | 0.34–0.40 s | 0.5–2.0 s |
| `base` | 0.69–0.75 s | 1.0–7.0 s |
| `small` | 2.2–2.4 s | 3.6–9.7 s |

The machine is shared, so separate runs of the same model differed by up to 3x; compare only numbers taken
back to back. Threads for `small` (quiet): 4 → 3.2 s, 6 → 3.2 s, 8 → 2.3 s, 10 → 2.7 s, 12 → 2.3 s (noisy; 8 is
the default). The first call after loading is slower (allocations), which is why the service warms up at startup.
Loading takes 2–4 s for each of the three models.

Cost of the vocabulary bias (`tools/ab_bias.py`, the two arms interleaved in one process): `tiny` 392 → 416 ms,
`base` 1045 → 1198 ms, `small` 3581 → 3755 ms (medians, during a busy period); about 0–15 % more.

### The second pass (2026-12-27)

`base` with the prompt below, on 155 clips in synthetic voices: the 77 of 230 commands in which some variant of the prompt had
made a mistake, and 78 short commands. "Wrong" is any difference from what was said, spelling included.

| | Wrong | Decoded twice |
|---|---|---|
| quick pass only | 35 | – |
| **the wider search where `avg_logprob` < −0.35** | **32** | 15 % |
| the wider search always | 30 | all |

What it puts right are names the prompt does not know ("ouch brook" → "Ashbrook", 3 of 3) and mumbled words ("NU." → "No.").

A single word is another matter: with the prompt, an unsure "no" became "Change the rating of TR 4.", a sentence of the prompt.
Short commands as the stream cuts them, 78 recorded and 30 as Chrome's microphone sent them:

| | Wrong of 108 | "no" wrong, of 6 |
|---|---|---|
| quick pass only | 16 | 4 |
| second pass (39 of them) with the prompt | 15 | 4 |
| **second pass without it** | **8** | **0** |

The eight: "redo" (3), "undo" (3: "and do", "on you"; the main app reads these as "undo"), "closed" and "delete it".

### A busy machine (2026-12-27)

Another laptop than the one above, an Intel Core i5-10310U (4 cores, 8 threads), with file sync and other work keeping its
processor at 98–100 %. `base`, 25 commands, the variants in rotation in one process; seconds, median / mean / longest:

| Quick pass | 4 threads (one per core) | 8 threads |
|---|---|---|
| normal priority | 3.7 / 4.0 / 7.5 | 3.8 / 4.5 / 8.9 |
| above normal | **2.1 / 2.1 / 2.6** | 1.7 / 1.7 / 1.9 |

In the running service, at normal priority, single commands took 39 and 68 s under this load: the threads of a
transcription wait for each other in thousands of small steps, and each wait lasts until the scheduler gets round to the
last of them. So `serve` raises its priority (`GRIDWRIGHT_VOICE_RAISE_PRIORITY`). That needs no rights on Windows, and the
work is a few seconds per command. Eight threads would save another 0.4 s, but would leave the browser and the main app
nothing of the processor for that time. The wide pass, at normal priority: 3.2 s with 4 threads, 4.1 s with 8.

### The form of the prompt (2026-12-27)

`base` on 78 short commands (26 words such as "no", "undo", "zoom in", "delete it" in three synthetic voices):

| `prompt` | `hotwords` | Wrong | Repetition loops |
|---|---|---|---|
| none | none | 12 | 0 |
| terms and commands as one comma-separated list, as the main app sent it until now | the terms | 12 ("no" → "Now", "New") | 3 ("zoom in", all three voices) |
| commands as plain sentences ("Zoom in. Open the breaker.") | the terms | 4 | 1, cut short |
| **the terms as a list, then commands as plain sentences** (what the main app sends now) | none | 5 ("closed" → "Close", all three voices; "stop" → "Start"; "no" → "NU") | 0 |

Whisper goes on in the style of its prompt: after a list it writes a list, and after "a 160 kVA transformer to S2" it writes
units and names that way ("kVA", not "kV-a"; "TR 7", not "TR7"). That works in both directions: with "a battery of 25 kW and
50 kWh" as its last sentence, "kilowatts" came out as "kWh" in 3 of 5 sentences; with "put 30 kW of solar on S2" instead, in
none (but "a hundred kilowatt hours" as "100 kW"). The sentence that stands in the prompt itself comes out perfect, so a
prompt must not be judged on its own examples. Names of the shape "BT14" were right in 30 of 30 commands with it (29 of 30
before). The names of all feeders as `hotwords` put none right that was wrong before. What stays: numbers that run together
("three 20 kVA loads" → "320 kVA loads"), "to" as a dash ("TR 7-1000 kVA"), and some names it does not know; the main app
deals with these.

### What this means

- The vocabulary bias from the main app matters more than the model size: without it every model mangles "busbar";
  with it even `tiny` got all ten right. The main app must always send a `prompt`, with sentences as they are said.
- `small` on this CPU makes the user wait ~3 s after each command, and live partials are off. `base` was as accurate
  on these commands and answers in ~1.3 s. **Recommendation:** keep `auto` (`small`) as the design says for
  accuracy on real voices, but set `GRIDWRIGHT_VOICE_MODEL=base` on this laptop if the wait feels long, and re-check with
  real speakers before changing the default. On a GPU, `auto` → `large-v3-turbo` should answer in well under a
  second (not measured: no GPU here).
- Synthetic speech is clean, unaccented and noise-free. Real microphones, Indian English, Hindi and Hinglish will be
  harder; an evaluation set with real speakers (V3 in the roadmap) is the honest next measurement. Hindi was not
  measured (this machine's SAPI has only an English voice).

## 7. The end of a turn (2026-12-28)

Silence alone has to choose: 0.5 s cuts "add a transformer at the end of S3, and ... make it 100 kVA" in two, and a longer wait makes
every command slow. Smart Turn listens to how it was said.

Measured with the service's own class on 240 clips of real people from the model's public test set
(`pipecat-ai/smart-turn-data-v3.2-test`): right on 94 %, AUC 0.985. What it calls finished after 250 ms of silence:

| Threshold | finished sentences | unfinished ones, wrongly |
|---|---|---|
| 0.3 | 98 % | 15 % |
| 0.5 | 96 % | 9 % |
| **0.7** | **92 %** | **4 %** |

So there are three answers: from 0.7 the turn is over at once, up to 0.3 it goes on until `PAUSE_MS`, and in between `SILENCE_MS`
decides as before. One answer takes 0.2 to 0.35 s on this laptop under load. Sentences of a speech synthesiser that are cut off do
not show what it can do (AUC 0.68).

## 8. The voice (2026-12-28)

"Added transformer D T 2, 250 k V A, at S 3." has to be understood at once. Measured is how many words Whisper `base` gets wrong
when it listens to 22 replies of the app:

| Voice, steps | words wrong |
|---|---|
| F1: 2 / 3 / 4 / 5 / 6 steps | 86 / 31.5 / 18.5 / 13.6 / 11.7 % |
| **F3, 5 steps** | **11.7 %** |
| M1 / M2, 5 steps | 16.0 / 14.8 % |

- One second of speech takes 0.42 s to make at five steps on mains power, 0.6 to 0.7 s on battery with other work running.
- **Phrases**: a text is made phrase by phrase, and a long first sentence begins at its first comma: the first sound comes after 1.6 s
  instead of 3.7 s (median, on battery), with as many words wrong.
- **Speed**: at 1.2 there are 19.4 % wrong, at 1.35 41.9 %, so it stays at 1.05.
- Short phrases ("One moment.") are kept, so they come at once the second time.
- **Licence**: the weights are under OpenRAIL-M. Whoever runs the service downloads them; they are not part of this repository. The
  voice must be made known as a machine's and must not imitate a real person: Gridwright says "a computer voice" on its button.
- Supertonic 3 takes the place of Kokoro-82M, which the design had planned.

## 9. Measuring

From `gridwright-voice/` with the venv (see the README):

```
powershell -ExecutionPolicy Bypass -File tools/make_samples.ps1         # var/samples/*.wav
uv run gridwright-voice bench var/samples/*.wav --runs 3 --model small --hotwords "busbar,feeder,..." --prompt "..."
uv run python tools/ab_bias.py small var/samples/switch_to_schematic.wav var/samples/confirm.wav
GRIDWRIGHT_VOICE_MODEL=small uv run gridwright-voice serve        # in another terminal
uv run python tools/smoke_stream.py ws://127.0.0.1:8096/v1/stream var/samples/*.wav
GRIDWRIGHT_VOICE_TEST_REAL=1 GRIDWRIGHT_VOICE_TEST_MODEL=small uv run pytest -q tests/test_real_model.py
```

## Change history

| Date | Change |
|---|---|
| 2026-12-20 | First version with the V1 measurements (`tiny`, `base`, `small` on CPU; `large-v3-turbo` not downloaded: no GPU) |
| 2026-12-20 | Review fix (F10): a cached model loads with no request to Hugging Face (`local_files_only` first, download only when missing or incomplete); `models pull` still asks the hub; `check` reports where the files were found |
| 2026-12-27 | Transcripts bounded by the length of the clip (`max_new_tokens`), repetition loops cut to one phrase, a mark repeated over and over cut off; the form of the prompt measured on short commands; finals the quick pass is unsure of decoded once more with a beam of 5, single words without the prompt; one thread per core; `serve` at a raised priority on Windows, measured on a busy machine; speech counts from 120 ms |
| 2026-12-28 | The end of a turn (7) and the voice (8) chosen and measured; "Measuring" is section 9 |
