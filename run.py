"""Start the SMC Order Block Terminal:  python run.py"""
import os
import sys

from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)                 # engine.py / scanner_service.py live next to this file
load_dotenv(os.path.join(HERE, ".env"))

import uvicorn  # noqa: E402

if __name__ == "__main__":
    host, port = os.getenv("HOST", "127.0.0.1"), int(os.getenv("PORT", "8000"))
    print(f"\n  SMC Order Block Terminal  ->  http://{'localhost' if host == '127.0.0.1' else host}:{port}\n")
    uvicorn.run("server.main:app", host=host, port=port, log_level="info")
