# Ghost C2 - Cleanup / Desinfeccao Completa
# Remove todos os rastros do stealer / Removes all stealer traces
# Execute com / Run with: powershell -EP Bypass -File cleanup.ps1

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Ghost C2 - Limpeza Completa" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

$errors = 0
$cleaned = 0

# 1. Matar processos do stealer / Kill stealer processes
Write-Host "[1/6] Matando processos do stealer..." -ForegroundColor Yellow

# Procura por processos python rodando s.py ou svchost.py
$procs = Get-Process -Name "python","python3","pythonw","wscript" -ErrorAction SilentlyContinue
foreach ($p in $procs) {
    try {
        $cmdline = (Get-CimInstance Win32_Process -Filter "ProcessId=$($p.Id)" -ErrorAction SilentlyContinue).CommandLine
        if ($cmdline -match "s\.py|svchost\.py|msedgeupdate\.py|msedgeupdate\.vbs|SystemService|MicrosoftEdgeUpdate|ghost") {
            Stop-Process -Id $p.Id -Force -ErrorAction Stop
            Write-Host "       Processo $($p.Id) encerrado ($cmdline)" -ForegroundColor Green
            $cleaned++
        }
    } catch {
        Write-Host "       Erro ao matar PID $($p.Id): $_" -ForegroundColor Red
        $errors++
    }
}

# Fallback: taskkill para qualquer python remanescente do stealer
try {
    $wmiProcs = Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe' OR Name='wscript.exe'" -ErrorAction SilentlyContinue
    foreach ($wp in $wmiProcs) {
        if ($wp.CommandLine -match "s\.py|svchost\.py|msedgeupdate\.py|msedgeupdate\.vbs|SystemService|MicrosoftEdgeUpdate|phantom") {
            taskkill /PID $wp.ProcessId /F 2>$null
            Write-Host "       Processo $($wp.ProcessId) encerrado (taskkill)" -ForegroundColor Green
            $cleaned++
        }
    }
} catch {}

Write-Host "       OK" -ForegroundColor Green

# 2. Remover arquivos instalados / Remove installed files
Write-Host "[2/6] Removendo arquivos do stealer..." -ForegroundColor Yellow

# Diretorios de instalacao (v5 e v6)
$installDirs = @(
    (Join-Path $env:APPDATA "Microsoft\Windows\SystemService"),   # v5
    (Join-Path $env:APPDATA "Microsoft\Edge\Update")              # v6
)

foreach ($installDir in $installDirs) {
    if (Test-Path $installDir) {
        try {
            # Remover atributo oculto/sistema primeiro
            Get-ChildItem $installDir -Force -Recurse | ForEach-Object {
                $_.Attributes = 'Normal'
            }
            Remove-Item $installDir -Recurse -Force -ErrorAction Stop
            Write-Host "       Removido: $installDir" -ForegroundColor Green
            $cleaned++
        } catch {
            Write-Host "       Erro ao remover $installDir : $_" -ForegroundColor Red
            $errors++
        }
    } else {
        Write-Host "       $installDir nao encontrado (OK)" -ForegroundColor DarkGray
    }
}

# Local antigo (v4): TEMP
$tempFiles = @("s.py", "svc_host.bat", "svchost.py", "msedgeupdate.py", "msedgeupdate.vbs")
foreach ($f in $tempFiles) {
    $path = Join-Path $env:TEMP $f
    if (Test-Path $path) {
        try {
            Remove-Item $path -Force -ErrorAction Stop
            Write-Host "       Removido: $path" -ForegroundColor Green
            $cleaned++
        } catch {
            Write-Host "       Erro ao remover $path : $_" -ForegroundColor Red
            $errors++
        }
    }
}

# Limpar copias temporarias de DB do Chrome (ck_*.db, lg_*.db, hs_*.db)
Get-ChildItem $env:TEMP -Filter "ck_*.db" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
Get-ChildItem $env:TEMP -Filter "lg_*.db" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
Get-ChildItem $env:TEMP -Filter "hs_*.db" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

Write-Host "       OK" -ForegroundColor Green

# 3. Remover chave do Registro / Remove registry keys
Write-Host "[3/6] Removendo chave do registro (Run key)..." -ForegroundColor Yellow

$regPath = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$regNames = @("WindowsSystemService", "WindowsUpdate", "WindowsDefenderUpdate", "MicrosoftEdgeUpdate")

foreach ($name in $regNames) {
    try {
        $val = Get-ItemProperty -Path $regPath -Name $name -ErrorAction SilentlyContinue
        if ($val) {
            Remove-ItemProperty -Path $regPath -Name $name -Force -ErrorAction Stop
            Write-Host "       Removido: $regPath\$name" -ForegroundColor Green
            $cleaned++
        }
    } catch {
        # Tenta via reg.exe como fallback
        reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v $name /f 2>$null
    }
}

Write-Host "       OK" -ForegroundColor Green

# 4. Remover tarefas agendadas / Remove scheduled tasks
Write-Host "[4/6] Removendo tarefas agendadas..." -ForegroundColor Yellow

$taskNames = @("WindowsSystemService", "WindowsDefenderUpdate", "MicrosoftEdgeUpdateTaskUA")

foreach ($task in $taskNames) {
    try {
        $exists = schtasks /query /tn $task 2>$null
        if ($LASTEXITCODE -eq 0) {
            schtasks /delete /tn $task /f 2>$null
            Write-Host "       Removido: $task" -ForegroundColor Green
            $cleaned++
        }
    } catch {}
}

Write-Host "       OK" -ForegroundColor Green

# 5. Remover exclusoes do Defender / Remove Defender exclusions
Write-Host "[5/6] Removendo exclusoes do Windows Defender..." -ForegroundColor Yellow

# Remover exclusao de caminho
try {
    $exclusions = (Get-MpPreference -ErrorAction SilentlyContinue).ExclusionPath
    if ($exclusions) {
        foreach ($exc in $exclusions) {
            if ($exc -match "SystemService|Edge\\Update|ghost") {
                Remove-MpPreference -ExclusionPath $exc -ErrorAction SilentlyContinue
                Write-Host "       Exclusao removida: $exc" -ForegroundColor Green
                $cleaned++
            }
        }
    }
} catch {
    Write-Host "       Nao foi possivel verificar exclusoes (precisa admin)" -ForegroundColor DarkGray
}

# Remover exclusao de processo
try {
    $procExclusions = (Get-MpPreference -ErrorAction SilentlyContinue).ExclusionProcess
    if ($procExclusions) {
        foreach ($exc in $procExclusions) {
            if ($exc -match "python") {
                Remove-MpPreference -ExclusionProcess $exc -ErrorAction SilentlyContinue
                Write-Host "       Exclusao processo removida: $exc" -ForegroundColor Green
                $cleaned++
            }
        }
    }
} catch {}

Write-Host "       OK" -ForegroundColor Green

# 6. Limpar rastros / Clean traces
Write-Host "[6/6] Limpando rastros..." -ForegroundColor Yellow

# Limpar PowerShell history (comando que baixou/executou o stealer)
$psHistoryPath = Join-Path $env:APPDATA "Microsoft\Windows\PowerShell\PSReadLine\ConsoleHost_history.txt"
if (Test-Path $psHistoryPath) {
    try {
        # Filtra linhas relacionadas ao stealer
        $lines = Get-Content $psHistoryPath -ErrorAction SilentlyContinue
        $filtered = $lines | Where-Object { $_ -notmatch "s\.py|svchost|msedgeupdate|ghost|SystemService|MicrosoftEdgeUpdate|stealer|RECEIVER" }
        $filtered | Set-Content $psHistoryPath -ErrorAction SilentlyContinue
        Write-Host "       Historico PS limpo" -ForegroundColor Green
        $cleaned++
    } catch {}
}

# Limpar prefetch (se admin)
try {
    $prefetchDir = "$env:SystemRoot\Prefetch"
    Get-ChildItem $prefetchDir -Filter "*PYTHON*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    Get-ChildItem $prefetchDir -Filter "*SVCHOST.PY*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    Get-ChildItem $prefetchDir -Filter "*MSEDGEUPDATE*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
} catch {}

# Limpar Recent files
try {
    $recentDir = Join-Path $env:APPDATA "Microsoft\Windows\Recent"
    Get-ChildItem $recentDir -Filter "*s.py*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    Get-ChildItem $recentDir -Filter "*svchost*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    Get-ChildItem $recentDir -Filter "*msedgeupdate*" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
} catch {}

Write-Host "       OK" -ForegroundColor Green

# ----------------------------------------------------------------
#  RESULTADO
# ----------------------------------------------------------------
Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Limpeza concluida!" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Itens limpos:  $cleaned" -ForegroundColor Green
if ($errors -gt 0) {
    Write-Host "  Erros:         $errors" -ForegroundColor Red
    Write-Host ""
    Write-Host "  Alguns itens precisam de privilegio admin." -ForegroundColor Yellow
    Write-Host "  Execute novamente como Administrador se necessario." -ForegroundColor Yellow
}
Write-Host ""
Write-Host "  Diretorio do stealer:" -ForegroundColor Cyan
Write-Host "    $(Join-Path $env:APPDATA 'Microsoft\Edge\Update')" -ForegroundColor White
Write-Host "    (v5: $(Join-Path $env:APPDATA 'Microsoft\Windows\SystemService'))" -ForegroundColor DarkGray
Write-Host ""
Write-Host "  Recomendacao: reinicie o computador." -ForegroundColor Yellow
Write-Host ""

Read-Host "Pressione Enter para sair"
