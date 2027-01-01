param(
    [Parameter(Mandatory = $true)][string]$OutputDirectory
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$script = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'sample-en.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Output directory must not exist.' }
$speaker = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $speaker.SelectVoice('Microsoft Zira Desktop')
    $speaker.Rate = -1
    $audioDirectory = Join-Path $OutputDirectory 'audio'
    New-Item -ItemType Directory -Path $audioDirectory | Out-Null
    foreach ($segment in $script.segments) {
        $target = Join-Path $audioDirectory $segment.audio
        $speaker.SetOutputToWaveFile($target)
        $speaker.Speak([string]$segment.text)
        $speaker.SetOutputToNull()
    }
} finally {
    $speaker.Dispose()
}
