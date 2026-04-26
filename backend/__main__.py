"""Allow running as: python -m backend --local / --prod"""
import argparse
import uvicorn
from core.config import get_settings, MODE_PORTS

parser = argparse.ArgumentParser(description="Noteweave Backend")
group = parser.add_mutually_exclusive_group()
group.add_argument("--local", action="store_const", const="local", dest="mode")
group.add_argument("--prod", action="store_const", const="prod", dest="mode")
parser.set_defaults(mode="local")
args = parser.parse_args()

s = get_settings()
port = MODE_PORTS[args.mode]
uvicorn.run("main:app", host=s.host, port=port, reload=(args.mode == "local"))
