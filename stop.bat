@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$conn=Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1; if(-not $conn){Write-Host '工作台未在运行'; exit 0}; $proc=Get-CimInstance Win32_Process -Filter ('ProcessId = ' + $conn.OwningProcess); if($proc.CommandLine -match 'server\.py'){Stop-Process -Id $conn.OwningProcess -Force; Write-Host '据理工作台已停止'}else{Write-Host '8765端口由其他程序使用，没有停止它'; exit 2}"
if errorlevel 1 pause
