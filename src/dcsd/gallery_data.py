"""Select local per-gallery storage without moving legacy data."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

from .config import local_preferences
from .site import Gallery


def existing_gallery(database):
    if not database.is_file():
        return None
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
        selected = connection.execute("SELECT value FROM settings WHERE key='gallery_url'").fetchone()
        if selected:
            return Gallery.parse(json.loads(selected[0]))
        row = connection.execute("SELECT board_id,url FROM posts LIMIT 1").fetchone()
    if row:
        gallery = Gallery.parse(row[1])
        if row[0] == gallery.id:
            return gallery
    return None


def gallery_paths(base, gallery):
    if existing_gallery(base.database) == gallery:
        return base
    folder = (base.data / "galleries" / gallery.kind / gallery.id).resolve()
    if base.data.resolve() not in folder.parents:
        raise ValueError("갤러리 데이터 경로가 로컬 데이터 폴더 밖에 있습니다.")
    paths = replace(base, data=folder)
    existing = existing_gallery(paths.database)
    if existing and existing != gallery:
        raise ValueError("저장된 갤러리와 선택한 주소가 다릅니다.")
    return paths


def selected_paths(base):
    selection = base.data / "active-gallery.txt"
    address = (selection.read_text(encoding="utf-8") if selection.is_file()
               else local_preferences(base.root / ".env").get("gallery_url"))
    return gallery_paths(base, Gallery.parse(address)) if address else base
