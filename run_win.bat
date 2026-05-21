@echo off
:: ============================================
::  SafeVault — Run Flask Server on Windows
:: ============================================

cls
echo ==========================================
echo   SafeVault ^| Khoi dong Flask tren Windows
echo ==========================================
echo.

:: 1. Tao chung chi SSL (neu chua co)
if not exist "raspi_deploy\ssl\cert.pem" (
    echo [*] Dang tao chung chi SSL...
    py raspi_deploy\generate_ssl.py
)

:: 2. Chay server
echo.
echo [*] Dang khoi dong Flask Server...
cd raspi_deploy
py app.py
pause
