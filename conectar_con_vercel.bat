@echo off
title UrbanBuild - Conectar GPU Local con Vercel (tunel Cloudflare)
chcp 65001 > nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0conectar_con_vercel.ps1"
echo.
pause
