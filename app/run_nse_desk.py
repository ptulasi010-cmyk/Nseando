import os
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent
os.chdir(APP_ROOT)
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import uvicorn

if __name__ == "__main__":
    uvicorn.run("nse_desk.desk_main:app", host="127.0.0.1", port=8001)
