from .generic import YtDlpExtractor


class YouTubeExtractor(YtDlpExtractor):
    """Handle: @nome, nome ou ID de canal (UC...). Lives de membros exigem cookies."""
    platform = "youtube"

    def channel_url(self, target: dict) -> str:
        if target.get("url"):
            return target["url"]
        h = target["handle"].lstrip("@")
        if h.startswith("UC") and len(h) == 24:
            return f"https://www.youtube.com/channel/{h}/live"
        return f"https://www.youtube.com/@{h}/live"
