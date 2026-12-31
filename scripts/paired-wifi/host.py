"""Stable entry point for the existing Windows launcher."""
import argparse
import sys
from pathlib import Path

if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from engine.host import launch
    parser = argparse.ArgumentParser(prog="Diannow Pro")
    parser.add_argument("--state",type=Path,required=True)
    raise SystemExit(launch(parser.parse_args().state))
