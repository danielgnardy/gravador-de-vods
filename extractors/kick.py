from .generic import YtDlpExtractor


class KickExtractor(YtDlpExtractor):
    """Kick usa Cloudflare; se aparecer 403 constante, instale `curl_cffi` (yt-dlp usa impersonation)."""
    platform = "kick"
    url_template = "https://kick.com/{handle}"
