import base64
from bisect import bisect_right
import json
import os
from pathlib import Path
import re
import subprocess
from threading import Thread

from PIL import Image, ImageDraw, ImageFont

from languages import count_scripts


WINDOWS = Path(os.environ.get('SystemRoot', r'C:\Windows'))
POWERSHELL = WINDOWS / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
VOICE_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $synth.GetInstalledVoices() | Where-Object Enabled | ForEach-Object { $_.VoiceInfo.Name }
}
catch [System.Management.Automation.MethodInvocationException] {}
finally { $synth.Dispose() }
[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]::AllVoices |
    ForEach-Object { $_.DisplayName }
'''
SCRIPT_FONTS = {
    'ar': 'arial.ttf', 'hi': 'Nirmala.ttc', 'ja': 'YuGothM.ttc',
    'ko': 'malgun.ttf', 'zh': 'msyh.ttc',
}
SPEECH_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
function Invoke-DesktopSpeech($request) {
    Add-Type -AssemblyName System.Speech
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    try {
        if ($request.language) {
            $voices = $synth.GetInstalledVoices() | Where-Object {
                $_.Enabled -and $_.VoiceInfo.Culture.TwoLetterISOLanguageName -eq $request.language
            }
            $voice = $voices | Where-Object { $_.VoiceInfo.Name -eq $request.voice } | Select-Object -First 1
            if (-not $voice -and -not $request.voice) { $voice = $voices | Select-Object -First 1 }
            if (-not $voice) { return $false }
            $synth.SelectVoice($voice.VoiceInfo.Name)
        }
        $synth.Rate = [int]$request.rate
        $synth.Speak([string]$request.text)
        return $true
    }
    finally { $synth.Dispose() }
}
function Invoke-WindowsSpeech($request) {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $synth = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]::new()
    try {
        $voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object {
            $_.Language.Split('-')[0] -eq $request.language
        }
        $voice = $voices | Where-Object { $_.DisplayName -eq $request.voice } | Select-Object -First 1
        if (-not $voice) { $voice = $voices | Select-Object -First 1 }
        if (-not $voice -and $request.language) { throw 'No installed voice for this language' }
        if ($voice) { $synth.Voice = $voice }
        if ($request.rate) { $synth.Options.SpeakingRate = 1.0 + 0.1 * $request.rate }
        $operation = $synth.SynthesizeTextToStreamAsync([string]$request.text)
        $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
            $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Length -eq 1 -and
            $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
        } | Select-Object -First 1
        $type = [Windows.Media.SpeechSynthesis.SpeechSynthesisStream, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
        $task = $asTask.MakeGenericMethod($type).Invoke($null, @($operation))
        $stream = $task.GetAwaiter().GetResult()
        try {
            $audio = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream)
            try {
                $player = [System.Media.SoundPlayer]::new($audio)
                try { $player.PlaySync() }
                finally { $player.Dispose() }
            }
            finally { $audio.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    finally { $synth.Dispose() }
}
$reader = New-Object System.IO.StreamReader ([Console]::OpenStandardInput()), ([Text.Encoding]::UTF8)
try { $request = $reader.ReadToEnd() | ConvertFrom-Json }
finally { $reader.Dispose() }
$played = $false
try { $played = Invoke-DesktopSpeech $request }
catch [System.Management.Automation.MethodInvocationException] {}
if (-not $played) { Invoke-WindowsSpeech $request }
'''


def align_lines(source, translation):
    """Pair lines within matching paragraphs and keep ambiguous sections together."""
    source = '\n'.join(source.strip().splitlines())
    translation = '\n'.join(translation.strip().splitlines())
    if not source or not translation:
        return [(source, translation)] if source or translation else []

    originals = re.split(r'\n\s*\n', source)
    translations = re.split(r'\n\s*\n', translation)
    if len(originals) != len(translations):
        return [(source, translation)]

    result = []
    for original, translated in zip(originals, translations):
        original_lines = original.splitlines()
        translated_lines = translated.splitlines()
        if len(original_lines) == len(translated_lines):
            result.extend(zip(original_lines, translated_lines))
        else:
            result.append((original, translated))
    return result


def _translation_font(text):
    counts = count_scripts(text)
    script = 'ja' if counts['ja'] else max(SCRIPT_FONTS, key=counts.__getitem__)
    preferred = SCRIPT_FONTS[script] if counts[script] else 'segoeui.ttf'
    for filename in dict.fromkeys((preferred, 'segoeui.ttf', 'arial.ttf')):
        try:
            return ImageFont.truetype(WINDOWS / 'Fonts' / filename, 24)
        except OSError:
            continue
    return ImageFont.load_default(size=24)


def _wrapped_lines(text, font, max_width):
    for line in text.split('\n'):
        line = line.strip()
        while font.getlength(line) > max_width:
            fitting = bisect_right(range(1, len(line) + 1), max_width,
                                   key=lambda length: font.getlength(line[:length]))
            fitting = max(1, fitting)
            cutoff = line.rfind(' ', 0, fitting + 1)
            cutoff = cutoff if cutoff > 0 else fitting
            yield line[:cutoff]
            line = line[cutoff:].lstrip()
        yield line


def export_translation_image(image, translation, path):
    """Save the source image, when available, and a readable translation in one PNG."""
    margin = 28
    source = None
    if image is not None:
        source = image.convert('RGBA')
        source.thumbnail((1144, 1600), Image.Resampling.LANCZOS)
    width = max(640, source.width + 2 * margin if source is not None else 0)
    font = _translation_font(translation)
    lines = list(_wrapped_lines(translation.replace('\r\n', '\n'), font, width - 2 * margin))
    line_height = sum(font.getmetrics()) + 8
    text_top = margin if source is None else source.height + 2 * margin
    output = Image.new('RGB', (width, text_top + len(lines) * line_height + margin), '#ffffff')
    if source is not None:
        output.paste(source, ((width - source.width) // 2, margin), source)
    draw = ImageDraw.Draw(output)
    baseline = text_top + font.getmetrics()[0]
    for line in lines:
        draw.text((margin, baseline), line, fill='#1d2735', font=font, anchor='ls')
        baseline += line_height
    output.save(path, format='PNG')


def speech_command(script):
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    return [str(POWERSHELL), '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded]


def installed_voices():
    try:
        result = subprocess.run(speech_command(VOICE_SCRIPT), timeout=8, capture_output=True,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return sorted(set(result.stdout.decode('utf-8-sig', errors='replace').splitlines()) - {''})


def speak_text(text, language='', *, voice='', rate=0):
    """Start offline Windows speech and return the process for playback control."""
    data = {'text': text, 'language': language.split('-')[0]}
    if voice:
        data['voice'] = voice
    if rate:
        data['rate'] = rate
    request = json.dumps(data, ensure_ascii=False).encode('utf-8')
    process = subprocess.Popen(speech_command(SPEECH_SCRIPT),
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    Thread(target=process.communicate, kwargs={'input': request}, daemon=True).start()
    return process
