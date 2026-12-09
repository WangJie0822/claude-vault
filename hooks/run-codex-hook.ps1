# The Windows manifest embeds this script in the host shell.
$ErrorActionPreference = 'Stop'
try {
    $root = $env:PLUGIN_ROOT
    if ($PSCommandPath -and [IO.Path]::GetFileName($PSCommandPath) -eq 'run-codex-hook.ps1') {
        $root = [IO.Path]::GetDirectoryName($PSScriptRoot)
    }
    if (!$root -or $root -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)' -or $root.Contains([char]34)) { exit 0 }
    $entry = [IO.Path]::Combine($root, 'context_vault', 'codex_entry.py')
    if (![IO.File]::Exists($entry)) { exit 0 }
    $env:NoDefaultCurrentDirectoryInExePath = '1'
    $dirs = $env:PATH.Split(';') -match '^(?:[A-Za-z]:[\\/]|\\\\)'
    $env:PATH = $dirs -join ';'
    foreach ($name in 'py.exe', 'python3.exe', 'python.exe') {
        foreach ($dir in $dirs) {
            $exe = [IO.Path]::Combine($dir, $name)
            if ([IO.File]::Exists($exe)) {
                # Standard-library entry: skip site initialization and third-party startup hooks.
                # Inherit stdin and stdout directly, without PowerShell transcoding.
                $start = [Diagnostics.ProcessStartInfo]::new($exe, ('-S ' + [char]34 + $entry + [char]34))
                $start.UseShellExecute = $false
                $child = [Diagnostics.Process]::Start($start)
                try { $child.WaitForExit() } finally { $child.Dispose() }
                exit 0
            }
        }
    }
} catch {
    [Console]::Error.WriteLine('[context-vault] Codex hook unavailable')
}
exit 0
