#!/bin/bash
# KronPapir.ro - Cron Setup
# Joburi programate:
#   06:00 - Scrape + 5 articole locale (dimineața)
#   14:00 - Scrape + 5 articole locale (după-amiaza)
#   08:00, 17:00 - Reporter comunicate oficiale (ai/press_reporter.py)
#   22:00 - Editoriale zilnice (3 editoriale: național, internațional, tematic)
#   03:30 - Arhivare articole brute (zilnic)
#   04:30 - Audit SEO (duminica)
#   05:00 - PageSpeed Insights (duminica, seo/pagespeed.py)
#   05:40, 13:40 - Locuri de muncă AJOFM Brașov (sources/ajofm.py)
#   05:50, 13:50 - Proiecte HCL, licitații și achiziții de pe brasovcity.ro (sources/brasovcity.py)
#   07:20         - Statistici ONRC pe județe (sources/onrc.py) și raportul lunar ONRC, publicat o dată pe lună (reports/onrc_report.py)
#   06:30 pe 1 ale lunii - Raport lunar AJOFM, ca ciornă (reports/ajofm_report.py)
#   06:45, 14:45 - Ilustrator: o schiță în creion pentru cel mai nou articol fără imagine (ai/illustrator.py)

set -e

APP_DIR="/home/kronpapir/app"
VENV_PYTHON="$APP_DIR/venv/bin/python"
PIPELINE="$APP_DIR/run_pipeline.py"
ARCHIVE="$APP_DIR/archive_articles.py"
SEO_AUDIT="$APP_DIR/seo_audit.py"
LOG_DIR="$APP_DIR/logs"
ENV_FILE="$APP_DIR/.env"

# Verifică că fișierele necesare există
if [ ! -f "$VENV_PYTHON" ]; then
    echo "❌ Python venv not found at $VENV_PYTHON"
    exit 1
fi

mkdir -p "$LOG_DIR"

# Construiește comanda cu încărcare .env
ENV_LOAD=""
if [ -f "$ENV_FILE" ]; then
    ENV_LOAD="set -a && source $ENV_FILE && set +a && "
fi

# Elimină cron-urile vechi KronPapir
crontab -l 2>/dev/null | grep -v -e "sources.ajofm" -e "sources.brasovcity" -e "sources.onrc" -e "reports.ajofm_report" -e "ai.illustrator" -e "seo.pagespeed" -e "run_pipeline.py" -e "archive_articles.py" -e "seo_audit.py" -e "KronPapir.ro - " | crontab -

# Adaugă cron jobs
(crontab -l 2>/dev/null; cat <<CRONEOF

# === KronPapir.ro - Pipeline Automat ===
# 05:40 si 13:40 - Locuri de munca AJOFM Brasov (max 10 min; retry intern, o cerere la 2 s)
40 5,13 * * * cd $APP_DIR && ${ENV_LOAD}timeout 600 $VENV_PYTHON -m sources.ajofm >> $LOG_DIR/cron_jobs_ajofm.log 2>&1

# 05:50, 13:50 - Documente oficiale Primăria Brașov (HCL în dezbatere, decizii HCL, licitații, achiziții)
50 5,13 * * * cd $APP_DIR && ${ENV_LOAD}timeout 600 $VENV_PYTHON -m sources.brasovcity >> $LOG_DIR/cron_brasovcity.log 2>&1
20 7 * * * cd $APP_DIR && ${ENV_LOAD}timeout 600 $VENV_PYTHON -m sources.onrc >> $LOG_DIR/cron_onrc.log 2>&1 && timeout 120 $VENV_PYTHON -m reports.onrc_report >> $LOG_DIR/cron_onrc.log 2>&1

# Pe 1 ale lunii 06:30 - Raport lunar AJOFM (ciornă pentru George; fără LLM)
30 6 1 * * cd $APP_DIR && ${ENV_LOAD}timeout 300 $VENV_PYTHON -m reports.ajofm_report >> $LOG_DIR/cron_ajofm_report.log 2>&1

# 06:45, 14:45 - Ilustrator AI (Opus, plafon lunar în config/agents.yaml; se oprește singur la plafon)
45 6,14 * * * cd $APP_DIR && ${ENV_LOAD}timeout 900 $VENV_PYTHON -m ai.illustrator --limit 1 >> $LOG_DIR/cron_illustrator.log 2>&1

# Duminica 05:00 - PageSpeed Insights pentru paginile principale (max 45 min; raport in data/seo/pagespeed/)
0 5 * * 0 cd $APP_DIR && ${ENV_LOAD}timeout 2700 $VENV_PYTHON -m seo.pagespeed >> $LOG_DIR/cron_pagespeed.log 2>&1

# Dimineata 06:00 - Scrape + 5 articole locale
0 6 * * * cd $APP_DIR && ${ENV_LOAD}$VENV_PYTHON $PIPELINE full >> $LOG_DIR/cron_morning.log 2>&1

# Dupa-amiaza 14:00 - Scrape + 5 articole locale
0 14 * * * cd $APP_DIR && ${ENV_LOAD}$VENV_PYTHON $PIPELINE full >> $LOG_DIR/cron_afternoon.log 2>&1

# 08:00 si 17:00 - Reporter comunicate oficiale (ai/press_reporter.py): Primărie, CJ, IPJ, ISU, Prefectură, ISJ
0 8,17 * * * cd $APP_DIR && ${ENV_LOAD}timeout 900 $VENV_PYTHON $PIPELINE report >> $LOG_DIR/cron_press_reporter.log 2>&1

# Seara 22:00 - Editoriale zilnice (ciorne pentru editor)
0 22 * * * cd $APP_DIR && ${ENV_LOAD}$VENV_PYTHON $PIPELINE editorial >> $LOG_DIR/cron_editorial.log 2>&1

# Noaptea 03:30 - Arhivare brute vechi (doar --raw-only)
30 3 * * * cd $APP_DIR && ${ENV_LOAD}$VENV_PYTHON $ARCHIVE --raw-only >> $LOG_DIR/cron_archive.log 2>&1

# Duminica 04:30 - Audit SEO
30 4 * * 0 cd $APP_DIR && ${ENV_LOAD}$VENV_PYTHON $SEO_AUDIT >> $LOG_DIR/cron_seo_audit.log 2>&1
CRONEOF
) | crontab -

echo "✅ Cron jobs configurate cu succes!"
echo ""
echo "Program zilnic KronPapir.ro:"
echo "  05:40, 13:40 - Locuri de muncă AJOFM Brașov"
echo "  06:00 - Scrape + 5 articole locale rescrise AI"
echo "  14:00 - Scrape + 5 articole locale rescrise AI"
echo "  08:00 - Reporter: meteo + pana la 5 stiri originale din comunicate oficiale"
echo "  17:00 - Reporter: pana la 5 stiri originale din comunicate oficiale"
echo "  22:00 - 3 editoriale: national + international + tematic"
echo "  03:30 - Arhivare articole brute vechi"
echo "  04:30 - Audit SEO (doar duminica)"
echo "  05:00 - PageSpeed Insights (doar duminica)"
echo ""
echo "Total zilnic: ~10 articole locale + 3 editoriale = 13 articole/zi"
echo "Modele: Sonnet 5.5 (știri) + Opus 5.5 (editoriale) — vezi CLAUDE_MODEL / CLAUDE_EDITORIAL_MODEL în .env"
echo ""
echo "Verifica cu: crontab -l"
echo ""
echo "Pentru a elimina cron-urile:"
echo "  crontab -l | grep -v -e 'run_pipeline.py' -e 'archive_articles.py' -e 'seo_audit.py' | crontab -"
