@echo off
REM ======================================================================
REM  Maestro - fim do dia: leva o COTACOES.json do portal para a aba
REM  COTACAO da planilha dos estagiarios e roda de novo a sincronizacao
REM  de pedidos (aba PEDIDOS).
REM
REM  AtualizarPlanilhaAntiga.bat            previa (nao grava nada)
REM  AtualizarPlanilhaAntiga.bat --gravar   grava agora
REM  Agendador: --gravar --diario --pedidos-tambem, a partir das 18:00,
REM  repetindo a cada 15 min: uma rodada concluida por dia; Excel aberto
REM  adia para a proxima tentativa. Nunca troca SYNC_NF_DADOS.
REM  Log em logs\planilha_antiga.log
REM ======================================================================
setlocal
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
pushd "%~dp0.."
if not exist logs mkdir logs
set "LOGTEMP=logs\planilha_antiga_%RANDOM%_%RANDOM%.tmp"
python -m cruzar_nf.sync_cotacoes_planilha %* > "%LOGTEMP%" 2>&1
set ERRO=%errorlevel%
for %%A in ("%LOGTEMP%") do if %%~zA gtr 0 (
    echo ==== %date% %time% ==== >> logs\planilha_antiga.log
    type "%LOGTEMP%" >> logs\planilha_antiga.log
    type "%LOGTEMP%"
)
del "%LOGTEMP%"
popd
exit /b %ERRO%
