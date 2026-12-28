from __future__ import annotations

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
CONFIG_DIR = PROJECT_ROOT / "config"
REPORTS_DIR = PROJECT_ROOT / "reports"
MODEL_CONFIG_PATH = CONFIG_DIR / "models.yaml"
DATABASE_PATH = DATA_DIR / "learning.db"
HOMEWORK_WORKSPACE_ROOT = Path("/Users/alston/Documents/Alston_Docker/小学辅导")
SYSTEM_LOG_FILE = PROJECT_ROOT / "reports" / "system.log"

