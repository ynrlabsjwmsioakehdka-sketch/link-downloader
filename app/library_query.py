"""Paged library projections over the existing History database on both devices.

Grid rows omit large captions. Searches still match the full text. The detail
lookup is also used for notifications so an intent cannot supply a file path
which isn't registered in download history.
"""
from __future__ import annotations

from importlib import import_module

from .history import like_arg

_KIND = """CASE
    WHEN platform LIKE '%公众号%' OR quality LIKE '%离线图文%' THEN '文章'
    WHEN quality LIKE '%音频%' OR quality LIKE '%音乐%' OR quality LIKE 'M4A%'
        OR quality LIKE 'MP3%' OR quality LIKE 'AAC%' OR quality LIKE 'Opus%'
        OR quality LIKE 'FLAC%' OR quality LIKE 'ALAC%' OR quality LIKE '杜比全景声%' THEN '音频'
    WHEN count > 0 OR quality LIKE '%图%' OR quality LIKE '%实况%' OR quality LIKE '%素材%'
        THEN CASE WHEN platform='豆包' THEN 'AI 生图' ELSE '图文' END
    ELSE '视频' END"""
_PLATFORM = "COALESCE(NULLIF(platform, ''), '网页')"
_WHERE = "COALESCE(kind, 'video')='video'"
_FIELDS = f"""id, COALESCE(NULLIF(custom_title,''),title,'') AS title,
    {_PLATFORM} AS platform, COALESCE(uploader,'') AS uploader, COALESCE(url,'') AS url,
    COALESCE(quality,'') AS quality, filepath, size, ts, section_id,
    COALESCE(title,'') AS orig_title, COALESCE(count,0) AS count, {_KIND} AS label"""


def _rows(cursor):
    fields = [c[0] for c in cursor.description]
    return [dict(zip(fields, row)) for row in cursor]


def page(history, search='', platform='', label='', offset=0, limit=48, section=-1, *, facets=True, desktop=False):
    offset, limit = max(0, int(offset)), min(500, max(1, int(limit)))
    clauses, args = [_WHERE], []
    kind = "desktop_kind(filepath, platform, quality, count)" if desktop else _KIND
    if platform:
        clauses.append(f"{_PLATFORM}=?")
        args.append(platform)
    if label:
        clauses.append(f"({kind})=?")
        args.append(label)
    if int(section) == 0:
        clauses.append("section_id IS NULL")
    elif int(section) > 0:
        clauses.append("section_id=?")
        args.append(int(section))
    if search.strip():
        fields = ("title", "custom_title", "caption", "uploader", "platform", "quality", "filepath")
        clauses.append("(" + " OR ".join(f"{key} LIKE ? ESCAPE '\\'" for key in fields) + ")")
        args.extend([like_arg(search.strip())] * len(fields))
    where = " AND ".join(clauses)
    with history._lock:
        db = history.conn
        if desktop:
            # Keep Android free of desktop readers. Reuse the initialized module
            # without invoking PySide's source inspection hook on every page.
            desktop_kind = import_module('.local_media', __package__).desktop_kind
            db.create_function("desktop_kind", 4, desktop_kind, deterministic=True)
        fields = _FIELDS.replace(_KIND, kind)
        rows = _rows(db.execute(f"SELECT {fields} FROM downloads WHERE {where} "
                                "ORDER BY ts DESC,id DESC LIMIT ? OFFSET ?", [*args, limit, offset]))
        result = {"rows": rows}
        if facets:
            result["total"] = db.execute(f"SELECT count(*) FROM downloads WHERE {where}", args).fetchone()[0]
            choices = db.execute(f"SELECT DISTINCT {_PLATFORM}, {kind} FROM downloads "
                                 f"WHERE {_WHERE} ORDER BY 1,2").fetchall()
            result["platforms"] = sorted({p for p, _ in choices})
            result["types"] = sorted({t for _, t in choices})
    return result


def by_uri(history, uri, row_id=None):
    condition = " AND id=?" if row_id is not None else ""
    args = (uri, row_id) if row_id is not None else (uri,)
    with history._lock:
        return _rows(history.conn.execute(
            f"SELECT {_FIELDS}, COALESCE(caption,'') AS caption FROM downloads WHERE {_WHERE} AND filepath=? "
            f"{condition} ORDER BY ts DESC,id DESC LIMIT 1", args))


def by_parse(history, parse_id):
    """Exact work ID only. Return every saved quality, most recent first, without captions.

    A content URI cannot be checked with os.path.exists. The Android caller
    picks the first readable entry (including partially deleted albums).
    """
    with history._lock:
        return _rows(history.conn.execute(
            f"SELECT {_FIELDS} FROM downloads WHERE {_WHERE} "
            "AND vkey=(SELECT pkey FROM parses WHERE id=? AND kind='video' AND pkey<>'') "
            "ORDER BY ts DESC,id DESC", (int(parse_id),)))


def album_keys(history):
    """Only image groups have a separate MediaStore order file."""
    with history._lock:
        return [row[0] for row in history.conn.execute(
            "SELECT filepath FROM downloads WHERE filepath IS NOT NULL AND "
            "(count > 0 OR quality LIKE '%图%' OR quality LIKE '%素材%' OR quality LIKE '%实况%')")]
