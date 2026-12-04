import os
import re


class PathError(ValueError):
    pass


def folder_name(label: str) -> str:
    """A tag or category as a single safe directory name."""
    name = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", label).strip(" .")
    return name[:100] or "_"


def within(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return os.path.commonpath([path, root]) == root


def save_path(config, tags, category, requested="", categories=None) -> str:
    """Where a download goes.

    1. a save path sent with the request (must be inside an allowed root)
    2. the first TAG_PATHS rule matching one of the tags or the category
    3. the category's own save path, set through the API
    4. DOWNLOAD_DIR/<category, else first tag>
    5. DOWNLOAD_DIR
    """
    roots = [str(config.download_dir), *config.tag_paths.values()]

    def checked(path):
        path = os.path.normpath(path)
        if not os.path.isabs(path) or not any(within(path, root) for root in roots):
            raise PathError(f"{path} is outside DOWNLOAD_DIR and TAG_PATHS")
        return path

    if requested:
        return checked(requested)
    labels = set(tags) | ({category} if category else set())
    for label, path in config.tag_paths.items():
        if label in labels:
            return path
    own = (categories or {}).get(category, {}).get("savePath") if category else ""
    if own:
        return checked(own)
    label = category or (tags[0] if tags else "")
    return os.path.join(str(config.download_dir), folder_name(label)) if label else str(config.download_dir)


def file_path(root: str, name: str) -> str:
    """Join a file name reported by the provider onto `root`, refusing escapes."""
    parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or ".." in parts or "\x00" in name:
        raise PathError(f"unsafe file name {name!r}")
    path = os.path.join(root, *parts)
    if not within(path, root):
        raise PathError(f"unsafe file name {name!r}")
    return path
