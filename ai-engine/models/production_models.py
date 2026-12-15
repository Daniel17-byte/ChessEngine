from config import paths as layout
from pathlib import Path

ROOT = layout.PRODUCTION
DEFAULT_MODEL = "miguelV2_best.pth"
MODELS = {
    "danibot.pth": ("DaniBot", "Începător", 1.5),
    "norisor.pth": ("Norisor V1", "Mediu", 0.75),
    "norisorV2_best.pth": ("Norisor V2", "Avansat", 0.75),
    "miguelV2_best.pth": ("Miguel V2", "Campion", 0.75),
}

def model_path(identifier):
    if identifier not in MODELS:
        raise ValueError("Unknown production model")
    path = ROOT / identifier
    if not path.is_file():
        raise ValueError("Production model is unavailable: " + identifier)
    return path

def available_models():
    return [dict(id=key, name=name, difficulty=level, available=(ROOT/key).is_file())
            for key, (name, level, _) in MODELS.items()]
