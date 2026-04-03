"""Allow running as: python -m backend"""
import uvicorn
from core.config import get_settings

s = get_settings()
uvicorn.run("main:app", host=s.host, port=s.port, reload=True)
