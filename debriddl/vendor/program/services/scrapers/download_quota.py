class _Ledger:
    """Hands the TorBox client a .torrent file DebridDl already holds."""

    def __init__(self):
        self.files: dict[str, bytes] = {}

    def torrent_file(self, key):
        return self.files.get(key)


ledger = _Ledger()
