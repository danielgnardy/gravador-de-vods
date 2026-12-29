"""Registro de plataformas -> (módulo, classe)."""
from importlib import import_module

_REGISTRY = {
    "twitch": ("twitch", "TwitchExtractor"),
    "kick": ("kick", "KickExtractor"),
    "youtube": ("youtube", "YouTubeExtractor"),
}

PLATFORMS = sorted(_REGISTRY)


def get_extractor(platform: str, settings, auth: dict | None = None):
    platform = platform.lower()
    if platform not in _REGISTRY:
        raise ValueError(f"Plataforma desconhecida: {platform}. Opções: {', '.join(PLATFORMS)}")
    mod_name, cls_name = _REGISTRY[platform]
    cls = getattr(import_module(f".{mod_name}", __name__), cls_name)
    return cls(settings, auth)
