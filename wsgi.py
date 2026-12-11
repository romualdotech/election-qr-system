from app import create_app
from sheets import start_sync_loop
app = create_app()
start_sync_loop(app)   # background Google Sheets sync every 30 s (keep gunicorn at 1 worker)
