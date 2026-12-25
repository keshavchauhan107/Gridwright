"""Gridwright Voice: the speech service for voice control of Gridwright.

Speech only: audio in, text out. No language model and no grid knowledge; the main app (``gridwright.voice``) decides
what a sentence means and sends the vocabulary bias with each stream. Layout (see docs/architecture.md):

    gridwright_voice.audio     PCM decoding, resampling, file decoding
    gridwright_voice.vad       Silero / energy VAD
    gridwright_voice.stt       engine Protocol, faster-whisper, executor
    gridwright_voice.session   segmenter + stream session
    gridwright_voice.events    stream message models (the contract)
    gridwright_voice.api       FastAPI app (HTTP + WS)
    gridwright_voice.client    reference stream client
    gridwright_voice.cli       Typer CLI
    gridwright_voice.config    settings (GRIDWRIGHT_VOICE_)
    gridwright_voice.errors    error codes
"""

__version__ = "0.1.0"
