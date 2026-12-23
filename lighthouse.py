"""Compatibility launcher. Keep the checkout's archive and model defaults."""
from pathlib import Path

from adenosine.cli import main, make_server

if __name__ == "__main__":
    main(base_dir=Path(__file__).resolve().parent)
