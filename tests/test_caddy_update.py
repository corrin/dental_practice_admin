"""Exercise the Windows file replacement on temporary files with no network or services."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Windows service coordinator")
@pytest.mark.parametrize(("scenario", "expected"), [
    ("discovery", "available 1 old 0"),
    ("newer", "current 1 old 0"),
    ("prerelease", "Unexpected Caddy release 1 old 0"),
    ("bad_signature", "Signature rejected 1 old 0"),
    ("bad_config", "Candidate rejects the installed configuration 1 old 0"),
    ("unhealthy", "Caddy update failed, previous version running 1 old 2"),
    ("repeat", "current 1 new 1"),
])
def test_proxy_update(tmp_path: Path, scenario: str, expected: str) -> None:
    script = r"""
    . .\scripts\caddy_update.ps1
    $case = $env:CASE
    $exe = Join-Path $env:STAGING 'caddy.exe'
    Set-Content $exe old
    $Apply = $case -ne 'discovery'
    $script:stops = 0
    $script:running = 1
    function Invoke-RestMethod {
        @{tag_name='v2.0.0';
          prerelease=($case -eq 'prerelease'); published_at='2026-01-01T00:00:00Z'}
    }
    function Get-CaddyVersion($Exe) {
        if ($case -eq 'newer') { return [version]'3.0.0' }
        if ((Get-Content $Exe) -eq 'new') { return [version]'2.0.0' }
        [version]'1.0.0'
    }
    function Get-CaddyCandidate($Release, $Version, $Directory) {
        if ($case -eq 'bad_signature') { throw 'Signature rejected' }
        Set-Content "$Directory\caddy.exe" new
        "$Directory\caddy.exe"
    }
    function Test-CaddyConfig { $case -ne 'bad_config' }
    function Test-CaddyService {
        $script:running -and !($case -eq 'unhealthy' -and $script:stops -eq 1)
    }
    function Stop-Service { $script:stops++; $script:running=0 }
    function Start-Service { $script:running=1 }
    $result = @{}
    try {
        Invoke-CaddyUpdate $exe $result
        if ($case -eq 'repeat') { Invoke-CaddyUpdate $exe $result }
        $status = $result.status
    } catch { $status = $_.Exception.Message }
    "$status $script:running $(Get-Content $exe) $script:stops"
    """


    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        cwd=Path(__file__).parents[1],
        env={**os.environ, "CASE": scenario, "STAGING": str(tmp_path)},
        text=True, capture_output=True, check=True,
    )
    assert result.stdout.strip() == expected, result.stderr
    assert [p.name for p in tmp_path.iterdir()] == ["caddy.exe"]
