@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
title Publication de Film Studio sur GitHub

echo.
echo  ==============================================
echo     Publication sur GitHub
echo  ==============================================
echo.
echo  Premiere fois : cree le depot sur votre compte GitHub et l'envoie.
echo  Fois suivantes : envoie simplement vos modifications.
echo.

rem --- 0. On publie bien Film Studio (et pas un autre projet dezippe ici par erreur)
if not exist "filmstudio\production.py" goto :pas_le_bon
if exist "core\jobs.py" goto :pas_le_bon
set "REPO=film-studio"

rem --- 1. Git et GitHub CLI ------------------------------------------------
where git >nul 2>nul || (
    echo Installation de Git...
    winget install -e --id Git.Git --silent --accept-package-agreements --accept-source-agreements
    set "PATH=!PATH!;%ProgramFiles%\Git\cmd"
)
where gh >nul 2>nul || (
    echo Installation de GitHub CLI...
    winget install -e --id GitHub.cli --silent --accept-package-agreements --accept-source-agreements
    set "PATH=!PATH!;%ProgramFiles%\GitHub CLI"
)
where git >nul 2>nul || goto :manque
where gh >nul 2>nul || goto :manque

rem --- 2. Connexion au compte GitHub (une seule fois) ---------------------
gh auth status >nul 2>nul
if errorlevel 1 (
    echo Connexion a GitHub : suivez les instructions, un navigateur va s'ouvrir.
    gh auth login --web --git-protocol https
    if errorlevel 1 goto :erreur
)
gh auth setup-git >nul 2>nul

rem --- 3. Depot GitHub : toujours VOTRE_COMPTE/film-studio, quel que soit celui que ce dossier visait avant
set "LOGIN="
for /f "delims=" %%u in ('gh api user -q .login') do set "LOGIN=%%u"
if not defined LOGIN goto :erreur
git config user.name >nul 2>nul
if errorlevel 1 (
    git config --global user.name "!LOGIN!"
    git config --global user.email "!LOGIN!@users.noreply.github.com"
)
gh repo view "!LOGIN!/!REPO!" >nul 2>nul
if errorlevel 1 (
    choice /c PV /n /m "Nouveau depot !REPO! : Public (P) ou priVe (V) ? "
    if errorlevel 2 (set "VIS=--private") else (set "VIS=--public")
    gh repo create "!REPO!" !VIS! --description "Courts-metrages d'animation par IA, en local (ComfyUI, Claude, ChatGPT, Qwen3-TTS)"
    if errorlevel 1 goto :erreur
)
set "URL=https://github.com/!LOGIN!/!REPO!.git"
if not exist ".git" (
    git init -b main >nul
    if errorlevel 1 goto :erreur
)
git remote get-url origin >nul 2>nul
if errorlevel 1 (git remote add origin "!URL!") else (git remote set-url origin "!URL!")

rem Reparations : verrou oublie par un git interrompu, fusion ou rebase restes en plan
rem (seul l'etat de git est efface : les fichiers du dossier ne sont jamais touches).
tasklist /fi "imagename eq git.exe" 2>nul | find /i "git.exe" >nul || (if exist ".git\index.lock" del /f /q ".git\index.lock")
for %%F in (MERGE_HEAD MERGE_MSG MERGE_MODE AUTO_MERGE CHERRY_PICK_HEAD REVERT_HEAD) do if exist ".git\%%F" del /f /q ".git\%%F"
if exist ".git\rebase-merge" rmdir /s /q ".git\rebase-merge"
if exist ".git\rebase-apply" rmdir /s /q ".git\rebase-apply"
set "CONFLIT="
if exist ".venv\Scripts\python.exe" for /f "delims=" %%F in ('.venv\Scripts\python.exe tools\conflits.py') do set "CONFLIT=%%F"
if defined CONFLIT (
    echo.
    echo  [ERREUR] Fichier abime par une fusion git ratee : !CONFLIT!
    echo           Dezippez a nouveau la derniere version de Film Studio dans ce dossier, puis relancez.
    pause
    exit /b 1
)

rem --- 4. Le depot recoit EXACTEMENT le contenu de ce dossier : on se place sur son historique
rem     (sans rien recuperer dans le dossier), puis on enregistre l'etat du dossier par-dessus.
rem Toujours sur la branche main (une operation git interrompue peut laisser HEAD « detache »)
git symbolic-ref HEAD refs/heads/main
git config core.autocrlf false
git ls-remote --exit-code origin main >nul 2>nul || git update-ref -d refs/remotes/origin/main >nul 2>nul
git fetch origin main >nul 2>nul
git rev-parse --verify origin/main >nul 2>nul
if not errorlevel 1 (
    git reset --soft origin/main
    if errorlevel 1 goto :erreur
)
git add -A
git diff --cached --quiet
if errorlevel 1 (
    git rev-parse --verify HEAD >nul 2>nul
    if errorlevel 1 (
        set "MSG=Version initiale de Film Studio"
    ) else (
        set "MSG="
        set /p "MSG=Description de cette version [Mise a jour] : "
        if not defined MSG set "MSG=Mise a jour"
    )
    git commit -q -m "!MSG!"
    if errorlevel 1 goto :erreur
) else (
    echo Aucune modification a enregistrer.
)
git push -u origin HEAD:refs/heads/main
if errorlevel 1 goto :erreur
rem Verification : le depot doit maintenant etre exactement a l'etat de ce dossier
git fetch origin main >nul 2>nul
for /f %%h in ('git rev-parse HEAD') do set "LOCAL=%%h"
for /f %%h in ('git rev-parse origin/main') do set "DISTANT=%%h"
if not "!LOCAL!"=="!DISTANT!" goto :erreur

echo.
echo  Publication terminee. Ouverture de la page du depot...
gh repo view "!LOGIN!/!REPO!" --web
pause
exit /b 0

:pas_le_bon
echo.
echo  [ERREUR] Ce dossier ne contient pas Film Studio (dossier filmstudio absent, ou fichiers
echo           d'Influenceurs IA Studio presents). Rien n'a ete publie.
echo           Lancez publier_github.bat depuis le dossier de Film Studio.
pause
exit /b 1

:manque
echo.
echo  Git ou GitHub CLI vient d'etre installe : fermez cette fenetre
echo  et relancez publier_github.bat pour qu'ils soient pris en compte.
pause
exit /b 1

:erreur
echo.
echo  La publication a echoue (voir les messages ci-dessus).
pause
exit /b 1
