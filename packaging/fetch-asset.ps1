function Get-Asset($Directory, $Name, $Url, $Expected) {
    New-Item -ItemType Directory -Force -Path $Directory | Out-Null
    $file = Join-Path $Directory $Name
    if ((Test-Path -LiteralPath $file -PathType Leaf) -and
        (Get-FileHash -LiteralPath $file).Hash -eq $Expected) { return }
    $partial = "$file.download"
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
        & curl.exe -fLsS -C - --connect-timeout 20 --max-time 600 -o $partial $Url
        $status = $LASTEXITCODE
        if ($status -eq 0) { break }
        if ((Test-Path -LiteralPath $partial -PathType Leaf) -and
            (Get-FileHash -LiteralPath $partial).Hash -eq $Expected) {
            $status = 0
            break
        }
        if (($status -eq 33 -or $status -eq 22) -and (Test-Path -LiteralPath $partial -PathType Leaf)) {
            Remove-Item -LiteralPath $partial
        }
    }
    if ($status -ne 0) { throw "Asset fetch failed: $Name (curl exit $status)" }
    if ((Get-FileHash -LiteralPath $partial).Hash -ne $Expected) {
        Remove-Item -LiteralPath $partial
        throw "Asset checksum mismatch: $Name"
    }
    Move-Item -Force -LiteralPath $partial -Destination $file
}
