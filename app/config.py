from pathlib import Path
import os
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_ROOT = Path(os.getenv("DATA_ROOT", str(ROOT / "data"))).expanduser().resolve()
DATA_DIR = DATA_ROOT / "jobs"
TEMPLATE_PATH = ROOT / "app" / "templates" / "base_template.pptx"
STATIC_DIR = ROOT / "app" / "static"

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
TEXT_MODEL = os.getenv("OPENAI_TEXT_MODEL", "gpt-5.6")
IMAGE_MODEL = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2")
IMAGE_QUALITY = os.getenv("OPENAI_IMAGE_QUALITY", "medium")
