"""Local history, translation cache, glossary and portable workspace files."""

from contextlib import contextmanager
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from time import time
import unicodedata


_SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    source TEXT NOT NULL,
    translation TEXT NOT NULL,
    source_language TEXT NOT NULL,
    target_language TEXT NOT NULL,
    favorite INTEGER NOT NULL,
    profile TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY NOT NULL,
    translation TEXT NOT NULL,
    timestamp REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS glossary (
    profile TEXT NOT NULL,
    position INTEGER NOT NULL,
    source TEXT NOT NULL,
    translation TEXT NOT NULL,
    PRIMARY KEY (profile, position)
);
"""
_CACHE_LIMIT = 500
_FORMAT_VERSION = 1


@dataclass(frozen=True)
class HistoryEntry:
    id: int
    timestamp: float
    source: str
    translation: str
    source_language: str
    target_language: str
    favorite: bool
    profile: str = ''


@dataclass(frozen=True)
class GlossaryEntry:
    source: str
    translation: str


def _has_history_profile(database):
    return any(column[1] == 'profile' for column in database.execute('PRAGMA table_info(history)'))


class WorkspaceData:
    def __init__(self, path):
        self.path = Path(path)

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        database = sqlite3.connect(self.path, timeout=2)
        try:
            database.execute('PRAGMA secure_delete = ON')
            database.executescript(_SCHEMA)
            with database:
                if not _has_history_profile(database):
                    database.execute('BEGIN IMMEDIATE')
                    if not _has_history_profile(database):
                        database.execute("ALTER TABLE history ADD COLUMN profile TEXT NOT NULL DEFAULT ''")
                yield database
        finally:
            database.close()

    def record(self, source, translation, source_language, target_language, *,
               timestamp=None, favorite=False, profile=''):
        timestamp = time() if timestamp is None else float(timestamp)
        if not math.isfinite(timestamp):
            raise ValueError('Некорректное время перевода.')
        with self._connect() as database:
            cursor = database.execute(
                'INSERT INTO history (timestamp, source, translation, source_language, target_language, favorite, '
                'profile) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (timestamp, source, translation, source_language, target_language, bool(favorite), profile),
            )
            return cursor.lastrowid

    def history(self, query='', *, favorites_only=False, limit=500, profile=None):
        if not self.path.exists():
            return []
        with self._connect() as database:
            database.create_function('casefold', 1, str.casefold, deterministic=True)
            rows = database.execute(
                'SELECT id, timestamp, source, translation, source_language, target_language, favorite, profile '
                'FROM history WHERE (? = 0 OR favorite = 1) '
                'AND (? IS NULL OR profile = ?) '
                'AND (instr(casefold(source), ?) OR instr(casefold(translation), ?)) '
                'ORDER BY timestamp DESC, id DESC LIMIT ?',
                (bool(favorites_only), profile, profile, query.strip().casefold(), query.strip().casefold(),
                 -1 if limit is None else limit),
            )
            return [HistoryEntry(*row[:6], bool(row[6]), row[7]) for row in rows]

    def history_profiles(self):
        if not self.path.exists():
            return []
        with self._connect() as database:
            return sorted((row[0] for row in database.execute('SELECT DISTINCT profile FROM history')),
                          key=str.casefold)

    def set_favorite(self, entry_id, favorite=True):
        if self.path.exists():
            with self._connect() as database:
                database.execute('UPDATE history SET favorite = ? WHERE id = ?', (bool(favorite), entry_id))

    def clear_history(self):
        if self.path.exists():
            with self._connect() as database:
                database.execute('DELETE FROM history')

    def get_cached(self, key):
        if not self.path.exists():
            return None
        with self._connect() as database:
            row = database.execute('SELECT translation FROM cache WHERE key = ?', (key,)).fetchone()
            return row[0] if row else None

    def put_cached(self, key, translation):
        with self._connect() as database:
            database.execute(
                'INSERT OR REPLACE INTO cache (key, translation, timestamp) VALUES (?, ?, ?)',
                (key, translation, time()),
            )
            database.execute(
                'DELETE FROM cache WHERE key IN '
                '(SELECT key FROM cache ORDER BY timestamp DESC, rowid DESC LIMIT -1 OFFSET ?)',
                (_CACHE_LIMIT,),
            )

    def clear_cache(self):
        if self.path.exists():
            with self._connect() as database:
                database.execute('DELETE FROM cache')

    def glossary(self, profile=''):
        if not self.path.exists():
            return []
        with self._connect() as database:
            rows = database.execute(
                'SELECT source, translation FROM glossary WHERE profile = ? ORDER BY position', (profile,),
            )
            return [GlossaryEntry(*row) for row in rows]

    def set_glossary(self, profile, entries):
        entries = [_glossary_entry(entry.source, entry.translation) for entry in entries]
        if not entries and not self.path.exists():
            return
        with self._connect() as database:
            database.execute('DELETE FROM glossary WHERE profile = ?', (profile,))
            database.executemany(
                'INSERT INTO glossary (profile, position, source, translation) VALUES (?, ?, ?, ?)',
                ((profile, pos, entry.source, entry.translation) for pos, entry in enumerate(entries)),
            )


def cache_key(text, source_language, target_language, *, model='', profile='', context=''):
    parts = (1, text, source_language, target_language, model, profile, context)
    encoded = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


@contextmanager
def _atomic_text_output(path, *, encoding='utf-8', newline=None):
    path = Path(path)
    temporary = NamedTemporaryFile(
        mode='w', encoding=encoding, newline=newline, dir=path.parent, delete=False,
    )
    try:
        with temporary:
            yield temporary
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def _read_document(path, kind, member, member_type):
    document = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if (not isinstance(document, dict) or document.get('format') != kind
            or type(document.get('version')) is not int or document['version'] != _FORMAT_VERSION
            or not isinstance(document.get(member), member_type)):
        raise ValueError('Формат файла или его версия не поддерживается.')
    return document[member]


def _write_document(path, kind, member, data):
    with _atomic_text_output(path) as output:
        json.dump({'format': kind, 'version': _FORMAT_VERSION, member: data},
                  output, indent=2, ensure_ascii=False, allow_nan=False)
        output.write('\n')


def _glossary_entry(source, translation):
    if not isinstance(source, str) or not isinstance(translation, str) or not source.strip() or not translation.strip():
        raise ValueError('В каждой строке глоссария нужны исходный термин и перевод.')
    return GlossaryEntry(source.strip(), translation.strip())


def read_glossary(path):
    path = Path(path)
    extension = path.suffix.casefold()
    if extension == '.json':
        rows = _read_document(path, 'ez-capture-translator-glossary', 'entries', list)
        if any(not isinstance(row, dict) for row in rows):
            raise ValueError('Некорректная запись глоссария.')
        return [_glossary_entry(row.get('source'), row.get('translation')) for row in rows]
    if extension != '.csv':
        raise ValueError('Выбери файл глоссария CSV или JSON.')
    try:
        with path.open(encoding='utf-8-sig', newline='') as source:
            sample = source.read(2048)
            source.seek(0)
            first_line = sample.splitlines()[0] if sample else ''
            delimiter = ';' if ';' in first_line and ',' not in first_line else ','
            reader = csv.reader(source, delimiter=delimiter, strict=True)
            if [name.strip().casefold() for name in next(reader, [])] != ['source', 'translation']:
                raise ValueError('В первой строке CSV нужны столбцы source и translation.')
            entries = []
            for row in reader:
                if not row:
                    continue
                if len(row) != 2:
                    raise ValueError(f'В строке {reader.line_num} CSV должны быть два столбца.')
                entries.append(_glossary_entry(*row))
            return entries
    except csv.Error as error:
        raise ValueError(f'Не удалось прочитать CSV: {error}') from error


def write_glossary(path, entries):
    path = Path(path)
    extension = path.suffix.casefold()
    entries = [_glossary_entry(entry.source, entry.translation) for entry in entries]
    if extension == '.json':
        _write_document(path, 'ez-capture-translator-glossary', 'entries', [asdict(entry) for entry in entries])
    elif extension == '.csv':
        with _atomic_text_output(path, encoding='utf-8-sig', newline='') as output:
            writer = csv.writer(output)
            writer.writerow(('source', 'translation'))
            writer.writerows((entry.source, entry.translation) for entry in entries)
    else:
        raise ValueError('Для глоссария выбери формат CSV или JSON.')


def _matches_term(text, term):
    pattern = re.escape(term.casefold())
    # Word boundaries help in languages that separate words with whitespace.
    # Japanese, Chinese and Thai terms commonly appear next to other letters.
    joined_scripts = ('CJK', 'HIRAGANA', 'KATAKANA', 'THAI', 'LAO', 'KHMER', 'MYANMAR')
    if term[0].isalnum() and not unicodedata.name(term[0], '').startswith(joined_scripts):
        pattern = r'(?<!\w)' + pattern
    if term[-1].isalnum() and not unicodedata.name(term[-1], '').startswith(joined_scripts):
        pattern += r'(?!\w)'
    return re.search(pattern, text) is not None


def build_prompt_context(text, glossary=()):
    context = {}
    folded = text.casefold()
    terms = [entry for entry in glossary if entry.source and _matches_term(folded, entry.source)]
    if terms:
        context['glossary'] = [[entry.source[:160], entry.translation[:160]] for entry in terms[:20]]
    return json.dumps(context, ensure_ascii=False) if context else ''


def _srt_timestamp(milliseconds):
    seconds, fraction = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{seconds:02},{fraction:03}'


def export_history(path, entries, *, format=None):
    path = Path(path)
    file_format = (format or path.suffix).casefold().lstrip('.')
    if file_format not in {'txt', 'srt'}:
        raise ValueError('Для истории выбери формат TXT или SRT.')
    entries = sorted(entries, key=lambda entry: (entry.timestamp, entry.id))
    with _atomic_text_output(path) as output:
        if file_format == 'txt':
            for entry in entries:
                timestamp = datetime.fromtimestamp(entry.timestamp, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
                output.write(f'[{timestamp}] {entry.source_language} → {entry.target_language}\n'
                             f'{entry.source}\n{entry.translation}\n\n')
            return
        if not entries:
            return
        starts = []
        origin = entries[0].timestamp
        for entry in entries:
            elapsed = round((entry.timestamp - origin) * 1000)
            starts.append(max(elapsed, starts[-1] + 1) if starts else 0)
        for index, (entry, start) in enumerate(zip(entries, starts), 1):
            end = min(start + 4000, starts[index]) if index < len(starts) else start + 4000
            text = '\n'.join(line for line in entry.translation.splitlines() if line.strip())
            output.write(f'{index}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n{text}\n\n')
