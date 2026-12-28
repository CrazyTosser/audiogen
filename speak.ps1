$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$s = [Windows.Media.SpeechSynthesis.SpeechSynthesizer,Windows.Media.SpeechSynthesis,ContentType=WindowsRuntime]::new()
$voice = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object DisplayName -eq "Microsoft $($args[1])"
if (!$voice) { throw "Voice unavailable" }
$s.Voice = $voice
$s.Options.SpeakingRate = [double]$args[2]
$method = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
}
$convert = $method.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
foreach ($file in (Get-ChildItem -LiteralPath $args[0] -Filter '*.txt')) {
    $op = $s.SynthesizeTextToStreamAsync([IO.File]::ReadAllText($file.FullName))
    $stream = $convert.Invoke($null,@($op)).GetAwaiter().GetResult()
    $reader = [IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream)
    $out = [IO.File]::Create($file.FullName + '.wav')
    try { $reader.CopyTo($out) } finally { $out.Dispose(); $reader.Dispose() }
}
