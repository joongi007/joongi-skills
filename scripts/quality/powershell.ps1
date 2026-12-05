param(
    [switch]$Write,
    [Parameter(Mandatory, ValueFromRemainingArguments)]
    [string[]]$Paths
)

$ErrorActionPreference = 'Stop'
Import-Module PSScriptAnalyzer -RequiredVersion 1.24.0
$failed = $false
foreach ($path in $Paths) {
    $absolutePath = (Resolve-Path -LiteralPath $path).Path
    $source = [IO.File]::ReadAllText($absolutePath)
    [string]$formatted = Invoke-Formatter -ScriptDefinition $source
    $formatted = $formatted.Replace("`r`n", "`n").TrimEnd("`n") + "`n"
    if ($Write) {
        if ($source -cne $formatted) {
            [IO.File]::WriteAllText($absolutePath, $formatted)
        }
        continue
    }

    if ($source -cne $formatted) {
        Write-Output "${path}: run the formatter"
        $failed = $true
    }
    foreach ($diagnostic in (Invoke-ScriptAnalyzer -Path $absolutePath -Severity Error, Warning)) {
        Write-Output "${path}:$($diagnostic.Line) $($diagnostic.RuleName) $($diagnostic.Message)"
        $failed = $true
    }
}
if ($failed) {
    exit 1
}
