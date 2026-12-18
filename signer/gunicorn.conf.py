# Production server settings for the signer. Gunicorn loads this file
# automatically from the working directory (/app in the image).
import os

bind = f"{os.environ.get('SIGNER_BIND_ADDR', '0.0.0.0')}:{os.environ.get('SIGNER_PORT', '8080')}"

# Requests mostly wait on SMTP and the Company API, so a few threaded workers
# are plenty. All state lives in SQLite (a fresh connection per call), so the
# workers share nothing in memory.
workers = 2
threads = 4

# Import app.py once in the master, so its database setup runs a single time
# before the workers fork.
preload_app = True

timeout = 30
graceful_timeout = 10
accesslog = "-"
errorlog = "-"
