import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key-replace-in-production-abc123")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))
LOG_DIR = Path(os.getenv("LOG_DIR", "./logs")).resolve()
TAIL_INTERVAL_SECONDS = float(os.getenv("TAIL_INTERVAL_SECONDS", "0.5"))
