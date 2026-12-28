param(
    [ValidateRange(1,120)][int]$Samples = 10,
    [string]$LogFile
)
$ErrorActionPreference = 'Stop'
if ($LogFile) {
    $lines = Get-Content -LiteralPath $LogFile
} else {
    Push-Location $PSScriptRoot
    try {
        docker compose ps studio
        $probe = @'
import wave, re, json, time
from websockets.sync.client import connect
with connect('ws://127.0.0.1:8765/progress',max_size=None,proxy=None) as ws:
    queue=json.loads(ws.recv(10))
    jobs=[j for b in queue.values() for j in b['jobs'].values()]
    print('chapters', len(queue), 'running', jobs.count('running'), 'queued', jobs.count('queued'))
from pathlib import Path
import os
for path in Path('/proc').glob('[0-9]*'):
    try:
        if 'python' not in (path/'comm').read_text() or path.name == str(os.getpid()):
            continue
        stats = dict(line.split(':',1) for line in (path/'status').read_text().splitlines())
        print('pid', path.name, 'state', stats['State'].strip(), 'rss', stats.get('VmRSS','?').strip(),
              'threads', stats['Threads'].strip(), 'libcuda', 'libcuda.so' in (path/'maps').read_text())
    except OSError:
        continue
events = Path('/sys/fs/cgroup/memory.events')
if events.exists():
    print(events.read_text())
saves=[]
for file in Path('/output/studio').glob('*/*.wav'):
    if not re.fullmatch(r'[0-9]+-[a-f0-9]{20}[.]wav',file.name):
        continue
    try:
        modified=file.stat().st_mtime
        if modified > time.time()-12*3600:
            with wave.open(str(file)) as w:
                saves.append((modified,w.getnframes()/w.getframerate()))
    except (OSError,wave.Error,EOFError):
        continue
if saves:
    saves.sort()
    span=saves[-1][0]-saves[0][0]
    duration=sum(v for _,v in saves)
    print('Last 12h: cached WAVs',len(saves),'audio seconds',round(duration),'first-to-last seconds',round(span),
          'last save seconds ago',round(time.time()-saves[-1][0]))
'@
        $probe | docker compose exec -T studio python -
        for ($i=0; $i -lt $Samples; $i++) {
            docker compose exec -T studio nvidia-smi --query-gpu=index,name,utilization.gpu,memory.used,memory.total,power.draw --format=csv
            if ($LASTEXITCODE -ne 0) { Write-Warning 'Unable to query GPUs in studio'; break }
            if ($i+1 -lt $Samples) { Start-Sleep -Seconds 1 }
        }
        $lines = docker compose logs --no-color --tail 20000 studio
        if ($LASTEXITCODE -ne 0) { throw 'Cannot read studio logs' }
    } finally { Pop-Location }
}
$workers = @{}
$inv = [Globalization.CultureInfo]::InvariantCulture
foreach ($line in $lines) {
    if ($line -notmatch 'pid=(\d+) .*?(model.ready|tts.saved|tts.attempt) (.*)') { continue }
    $workerId = $Matches[1]
    $eventName = $Matches[2]
    $details = $Matches[3]
    if (!$workers.ContainsKey($workerId)) {
        $workers[$workerId] = [ordered]@{Worker=$workerId; GPU='?'; Takes=0; Retries=0; AudioSec=0.0; WallSec=0.0; RTF=$null; LastSave='-'}
    }
    $w = $workers[$workerId]
    if ($details -match 'gpu=(\d+)') { $w.GPU=$Matches[1] }
    if ($eventName -eq 'tts.attempt' -and $details -match 'attempt=[23]') { $w.Retries++ }
    if ($eventName -eq 'tts.saved' -and $details -match 'duration=([0-9.]+) elapsed=([0-9.]+)') {
        $w.AudioSec += [double]::Parse($Matches[1],$inv)
        $w.WallSec += [double]::Parse($Matches[2],$inv)
        $w.Takes++
        if ($line -match '\d{4}-\d\d-\d\d \d\d:\d\d:\d\d') {$w.LastSave=$Matches[0]}
    }
}
if (!$workers.Count) { Write-Warning 'No tts.saved or model.ready events. Check DEBUG logs.' }
foreach ($w in $workers.Values) {
    if ($w.AudioSec -gt 0) { $w.RTF=[math]::Round($w.WallSec/$w.AudioSec,2) }
    [pscustomobject]$w
}
