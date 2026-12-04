"""Stub: DebridDl never ranks releases, so the real parser is not needed."""


class ParsedData:
    pass


def parse(*args, **kwargs):
    raise NotImplementedError("release parsing is not part of DebridDl")
