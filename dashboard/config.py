"""
Dashboard configuration.
"""

import os

from dotenv import load_dotenv


load_dotenv()

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")

APP_NAME = "Control Tower"

APP_VERSION = "v3.11"

CACHE_TTL_SECONDS = 60
