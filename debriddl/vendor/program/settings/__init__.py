from types import SimpleNamespace


def _provider():
    return SimpleNamespace(enabled=False, api_key="")


class _SettingsManager:
    settings = SimpleNamespace(
        downloaders=SimpleNamespace(
            proxy_url="",
            video_extensions=["mp4", "mkv", "avi"],
            movie_filesize_mb_min=1,
            movie_filesize_mb_max=-1,
            episode_filesize_mb_min=1,
            episode_filesize_mb_max=-1,
            real_debrid=_provider(),
            all_debrid=_provider(),
            debrid_link=_provider(),
            torbox=_provider(),
        )
    )

    def get_setting(self, name, default=None):
        return default


settings_manager = _SettingsManager()
