param([switch]$PrepareOnly, [string]$Speaker = "Ryan")
$ErrorActionPreference = "Stop"
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $base = (Get-Location).Path
    $book = $null
    $models = $null
    foreach ($root in @($base, (Split-Path -Parent $base))) {
        $candidate = Join-Path $root "sverzhin_vladimir_ishushii_bitvu.fb2"
        if (!$book -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            $book = $candidate
        }
        if (!$models -and (Test-Path -LiteralPath (Join-Path $root "models/qwen/config.json") -PathType Leaf)) {
            $models = Join-Path $root "models"
        }
    }
    if (!$book) { throw "Missing sverzhin_vladimir_ishushii_bitvu.fb2 in $base or its parent" }
    if (!$models) { throw "Missing models/qwen/config.json in $base or its parent" }
    Write-Host "Book: $book"
    Write-Host "Models: $models"
    $service = "benchmark-full"
    $options = @("--extended")
    if ($PrepareOnly) {
        $service = "benchmark"
        $options = @("--prepare-only")
    }
    docker compose --profile bench build --with-dependencies $service
    if ($LASTEXITCODE -ne 0) { throw "Benchmark build failed" }
    docker compose --profile bench run --rm --no-deps -v "${models}:/models:ro" -v "${book}:/source.fb2:ro" $service --book /source.fb2 --chapters 3 --speaker $Speaker @options
    if ($LASTEXITCODE -ne 0) { throw "Benchmark incomplete. Check output/bench and console." }
} finally {
    Pop-Location
}
