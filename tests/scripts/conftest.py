import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
# scripts/ holds the lib package and the entry scripts. Tests import them by plain name.
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
