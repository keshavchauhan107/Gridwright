# Synthesise the smoke-test commands with Windows SAPI into var/samples/ (16 kHz, 16-bit, mono WAV; git-ignored).
# Usage (from gridwright-voice/):  powershell -ExecutionPolicy Bypass -File tools/make_samples.ps1
# The file name is the expected transcript (words joined by "_"); tools/smoke_stream.py checks against it.

Add-Type -AssemblyName System.Speech
$dir = Join-Path $PSScriptRoot "..\var\samples"
New-Item -ItemType Directory -Force $dir | Out-Null
$phrases = @(
    "switch to schematic",
    "open feeder Ashbrook",
    "run a load flow",
    "add a horizontal busbar",
    "zoom to fit",
    "show the voltage overlay",
    "draw a circuit breaker below the busbar",
    "what if load grows by twenty percent",
    "open the hierarchy panel",
    "confirm"
)
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
Write-Output ("voice: " + $synth.Voice.Name)
foreach ($phrase in $phrases) {
    $name = ($phrase.ToLower() -replace " ", "_") + ".wav"
    $synth.SetOutputToWaveFile((Join-Path $dir $name), $format)
    $synth.Speak($phrase)
}
$synth.SetOutputToNull()
$synth.Dispose()
Get-ChildItem $dir -Filter *.wav | Select-Object Name, Length
