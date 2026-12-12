@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title Film Studio - rendu sur Google Colab

echo.
echo  ======================================================
echo     Film Studio - rendu sur Google Colab (installation)
echo  ======================================================
echo.

if not exist ".venv\Scripts\python.exe" (
    echo [ERREUR] Lancez d'abord install.bat : Film Studio n'est pas encore installe.
    pause
    exit /b 1
)

rem ---------------------------------------------------------------
rem 1. WSL + Ubuntu (le Colab CLI de Google ne fonctionne que sous Linux)
rem ---------------------------------------------------------------
where wsl >nul 2>&1 || goto :installer_wsl
wsl -d Ubuntu -- true >nul 2>&1 || goto :installer_wsl
echo [1/3] WSL et Ubuntu sont presents.
goto :outils

:installer_wsl
echo [1/3] WSL / Ubuntu absent : installation (droits administrateur).
net session >nul 2>&1
if errorlevel 1 (
    echo Demande des droits administrateur...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b 0
)
wsl --install -d Ubuntu
echo.
echo  ======================================================
echo   1. Redemarrez le PC si Windows le demande.
echo   2. Ubuntu s'ouvre et demande un nom d'utilisateur et un
echo      mot de passe : choisissez-les (le mot de passe ne
echo      s'affiche pas pendant la saisie, c'est normal).
echo   3. Relancez installer_colab.bat : la suite est automatique.
echo  ======================================================
pause
exit /b 0

:outils
rem ---------------------------------------------------------------
rem 2-3. Outils (uv, Colab CLI, cle SSH) puis connexion au compte Google
rem ---------------------------------------------------------------
echo [2/3] Outils et [3/3] connexion au compte Google...
".venv\Scripts\python.exe" -m filmstudio colab connecter
if errorlevel 1 (
    echo.
    echo [ERREUR] La connexion n'a pas abouti. Relancez installer_colab.bat.
    pause
    exit /b 1
)
echo.
echo  ======================================================
echo   Tout est pret. Dans Film Studio : Reglages, onglet
echo   " Google Colab ", cochez " Rendre sur Google Colab ".
echo   " Essai complet... " verifie toute la chaine.
echo  ======================================================
pause
