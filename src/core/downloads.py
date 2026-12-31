"""Resolve the device Downloads directory via Flet's StoragePaths service.

Uses Flet 1.2's ``StoragePaths.get_downloads_directory()`` when a real page
provides it (Android external storage, desktop XDG), and falls back to the
historical Android/iOS/home Downloads path when unavailable (web or tests).
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("downloads")


async def downloads_directory(page=None) -> str:
    """Return an existing Downloads directory path (never raises)."""
    try:
        paths = getattr(page, "storage_paths", None) if page is not None else None
        if paths is None:
            try:
                import flet as ft

                current = ft.context.page
                paths = getattr(current, "storage_paths", None)
                if paths is None:
                    paths = ft.StoragePaths()
            except Exception:
                paths = None
        if paths is not None and hasattr(paths, "get_downloads_directory"):
            directory = await paths.get_downloads_directory()
            if directory:
                os.makedirs(directory, exist_ok=True)
                return directory
    except Exception:
        logger.debug("StoragePaths downloads directory unavailable", exc_info=True)

    fallback = os.path.join(os.path.expanduser("~"), "Downloads")
    try:
        os.makedirs(fallback, exist_ok=True)
    except Exception:
        pass
    return fallback
