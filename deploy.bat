@echo off
:: ============================================
::  SafeVault — One-Click Deploy + Run on Pi
:: ============================================

set PI_IP=192.168.110.14
set PI_USER=quang
set PI_PATH=/home/quang/raspi_deploy
set LOCAL=d:\Iot\Lock_-main\raspi_deploy

cls
echo.
echo  ==========================================
echo    SafeVault ^| Deploy to Raspberry Pi
echo  ==========================================

echo  [1/3] Dang copy files len Pi...
scp "%LOCAL%\app.py"               %PI_USER%@%PI_IP%:%PI_PATH%/
scp "%LOCAL%\recognition_engine.py" %PI_USER%@%PI_IP%:%PI_PATH%/
scp "%LOCAL%\static\index.html"    %PI_USER%@%PI_IP%:%PI_PATH%/static/
scp "%LOCAL%\static\style.css"     %PI_USER%@%PI_IP%:%PI_PATH%/static/
scp "%LOCAL%\static\app.js"        %PI_USER%@%PI_IP%:%PI_PATH%/static/
scp "%LOCAL%\static\mobile_scan.html" %PI_USER%@%PI_IP%:%PI_PATH%/static/

echo.
echo  [2/3] Dang khoi dong lai Flask tren Pi...
ssh %PI_USER%@%PI_IP% "pkill -f app.py 2>/dev/null; sleep 1; cd %PI_PATH% && nohup python3 app.py > /tmp/safevault.log 2>&1 &"

echo.
echo  [3/3] DEPLOY THANH CONG! Mo: https://%PI_IP%:5000
pause
