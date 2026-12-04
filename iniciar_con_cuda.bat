@echo off
title UrbanBuild - Motor de IA DirectML (NVIDIA GeForce RTX 5050)
chcp 65001 > nul
echo ======================================================================
echo    URBANBUILD + URBIN IA - MOTOR DE IA CON DIRECTML (100%% LOCAL)
echo ======================================================================
echo  GPU prevista: NVIDIA GeForce RTX 5050 Laptop GPU (8 GB VRAM)
echo  Procesamiento: 100%% Local con ONNX Runtime DirectML
echo  Cero llamadas a APIs externas de pago o servidores remotos
echo ======================================================================
echo.

set PROJECT_DIR=%~dp0
cd /d "%PROJECT_DIR%"

echo Verificando si Node.js esta instalado...
where node >nul 2>nul
if %errorlevel% equ 0 (
    echo Node.js detectado. Iniciando arquitectura dual (Motor de IA en :8000 y Proxy Node en :3000)...
    start "UrbanBuild - Motor de IA" cmd /k "cd /d \"%PROJECT_DIR%\" && python cuda_ai_service.py"
    timeout /t 3 > nul
    start "UrbanBuild - Frontend Node" cmd /k "cd /d \"%PROJECT_DIR%\" && node server.js"
    echo.
    echo Sistema listo. Abre tu navegador en:
    echo    http://localhost:3000
) else (
    echo Node.js no esta instalado en el sistema.
    echo Iniciando Servidor Web Integrado + Motor de IA en puerto 8000...
    start "UrbanBuild - Servidor Web Integrado" cmd /k "cd /d \"%PROJECT_DIR%\" && python cuda_ai_service.py"
    echo.
    echo Sistema listo. Abre tu navegador en:
    echo    http://localhost:8000
)

echo.
echo Presiona cualquier tecla para cerrar esta ventana (los servicios continuaran en sus consolas).
pause > nul
