from .generic import StreamlinkExtractor


class TwitchExtractor(StreamlinkExtractor):
    platform = "twitch"
    url_template = "https://www.twitch.tv/{handle}"
