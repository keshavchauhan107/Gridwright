"""Voice control (docs/voice-control.md, ADR 0014).

The screen context, the command catalogue, the router and the stream proxy to the Gridwright Voice speech service. Grid
Voice only turns audio into text; what a sentence means is decided here, and mutations go through the chat turn.
"""
