#!/bin/sh
# Usage: sh start.sh bank|customer|desk|dashboard
set -e
case "$1" in
  bank)
    [ -f "$DATA_DIR/bank.db" ] || python data/seed_db.py
    exec uvicorn services.main:app --host 0.0.0.0 --port 8100 ;;
  customer)  exec streamlit run app/customer_app.py --server.port 8502 --server.address 0.0.0.0 --server.headless true ;;
  desk)      exec streamlit run desk/agent_desk.py --server.port 8501 --server.address 0.0.0.0 --server.headless true ;;
  dashboard) exec streamlit run dashboard/kpi_dashboard.py --server.port 8503 --server.address 0.0.0.0 --server.headless true ;;
  *) echo "unknown service: $1"; exit 1 ;;
esac
