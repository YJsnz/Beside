# Windows + PowerShell 7. Regenerate the offline demo and test archive.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$root = Join-Path $PSScriptRoot 'boat'
$story = Get-Content -Raw -Encoding utf8 (Join-Path $root 'story.json') | ConvertFrom-Json -AsHashtable
$assets = [ordered]@{}
$manifest = [ordered]@{format=$story.format; bookId=$story.bookId; editionId=$story.editionId; packRevision=$story.packRevision; scope=$story.scope; files=[ordered]@{}}
$clips = [ordered]@{}
foreach ($s in $story.segments) { $clips[$s.segmentId] = $s.text }
foreach ($a in $story.answers) { $clips[$a.id] = $a.say }
foreach ($q in $story.activities) {
    $clips[$q.id] = $q.ask
    foreach ($b in $q.branches) { $clips[$b.id] = $b.say }
}
foreach ($v in $story.fallbacks.Values) { if ($v.say) { $clips[$v.id] = $v.say } }
$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$zipBytes = [IO.MemoryStream]::new()
$zip = [IO.Compression.ZipArchive]::new($zipBytes, 'Create', $true)
function Add-DemoFile([string]$name, [byte[]]$bytes) {
    $stream = $zip.CreateEntry($name).Open()
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
    if ($name -ne 'manifest.json') {
        $manifest.files[$name] = [ordered]@{bytes=$bytes.Length; sha256=[Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)).ToLowerInvariant()}
    }
}
try {
    $voice.SelectVoice("Microsoft Huihui Desktop")
    $voice.Rate = -1
    Add-DemoFile 'story.json' ([IO.File]::ReadAllBytes((Join-Path $root 'story.json')))
    foreach ($s in $story.segments) {
        $bytes = [IO.File]::ReadAllBytes((Join-Path $root $s.illustration))
        Add-DemoFile $s.illustration $bytes
        $assets[$s.illustration] = 'data:image/svg+xml;base64,' + [Convert]::ToBase64String($bytes)
    }
    foreach ($id in $clips.Keys) {
        $audio = [IO.MemoryStream]::new()
        $voice.SetOutputToWaveStream($audio)
        $voice.Speak($clips[$id])
        $voice.SetOutputToNull()
        $bytes = $audio.ToArray()
        $audio.Dispose()
        $path = "audio/$id.wav"
        Add-DemoFile $path $bytes
        $chunk = 12
        while ($chunk + 8 -le $bytes.Length -and [Text.Encoding]::ASCII.GetString($bytes,$chunk,4) -ne 'data') {
            $size = [BitConverter]::ToUInt32($bytes,$chunk+4)
            $chunk += 8 + $size + ($size % 2)
        }
        if ($chunk + 8 -gt $bytes.Length) { throw "No WAV audio data for $id" }
        $bytesPerSecond = [BitConverter]::ToUInt32($bytes,28)
        $manifest.files[$path].durationMs = [Math]::Round(1000.0*[BitConverter]::ToUInt32($bytes,$chunk+4)/$bytesPerSecond)
        $assets[$id] = 'data:audio/wav;base64,' + [Convert]::ToBase64String($bytes)
    }
    Add-DemoFile 'manifest.json' ([Text.Encoding]::UTF8.GetBytes(($manifest | ConvertTo-Json -Depth 10)))
} finally {
    $voice.Dispose()
    $zip.Dispose()
}
[IO.File]::WriteAllBytes((Join-Path $root 'boat.storypack.zip'),$zipBytes.ToArray())
$zipBytes.Dispose()
$template = Get-Content -Encoding utf8 -Raw (Join-Path $PSScriptRoot 'preview.template.html')
$data = @{story=$story;assets=$assets} | ConvertTo-Json -Depth 15 -Compress -EscapeHandling EscapeHtml
[IO.File]::WriteAllText((Join-Path $root 'preview.html'), $template.Replace('/*DEMO_DATA*/null',$data))
Write-Output "Preview ready. $($clips.Count) audio clips."
