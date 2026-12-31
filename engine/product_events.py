# Copyright (c) 2026 Ansel
# SPDX-License-Identifier: MPL-2.0
"""Account-scoped notice cursors; notices never grant software or credit rights.

@玩家川行出品. Source: authenticated HTTPS, entitlements: EdDSA license.
"""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from urllib.parse import urlparse
from engine.local_file_lock import metadata_lock

RELEASE_REPOSITORY = 'Ansel-Poiesis/FoilPage'
LEGACY_RELEASE_REPOSITORIES = ('Ansel-Poiesis/FoilPage-source',)


def release_url(value) -> bool:
    if not isinstance(value, str) or len(value) > 2048:
        return False
    try:
        target = urlparse(value)
        if target.scheme != 'https' or target.netloc != 'github.com' or target.query or target.fragment:
            return False
        for repo in (RELEASE_REPOSITORY, *LEGACY_RELEASE_REPOSITORIES):
            prefix = '/' + repo
            if target.path.startswith(prefix + '/releases/'):
                suffix = target.path.removeprefix(prefix)
                return bool(re.fullmatch(
                    r'/releases/(?:latest|tag/v?\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?|download/v?\d+\.\d+\.\d+(?:-[A-Za-z0-9.-]+)?/[A-Za-z0-9_-]+\.[A-Za-z0-9.]+)',
                    suffix,
                ))
        return False
    except ValueError:
        return False


def notice_subject(base: str, account_id: str) -> str:
    return hashlib.sha256((base.rstrip('/') + '\0' + account_id).encode('utf-8')).hexdigest()


def _time(value) -> float:
    if not isinstance(value, str) or len(value) > 40:
        raise ValueError('invalid notice time')
    stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        raise ValueError('notice time must have zone')
    return stamp.timestamp()


class ProductEvents:
    def __init__(self, path: Path):
        self.path, self.lock = Path(path), threading.RLock()
        self._cache_stat: tuple[int, int, int] | None = None
        self._cache_parsed: dict | None = None

    @staticmethod
    def _empty_parsed() -> dict:
        return {'subjects': {}, 'announcements': {'stable': [], 'test': []}}

    def _load_parsed(self) -> dict:
        try:
            st = self.path.stat()
        except OSError:
            self._cache_stat = None
            self._cache_parsed = None
            return self._empty_parsed()
        if st.st_size > 1_000_000:
            self._cache_stat = None
            self._cache_parsed = None
            return self._empty_parsed()
        sig = (st.st_mtime_ns, st.st_size, st.st_ino)
        if self._cache_stat == sig and self._cache_parsed is not None:
            return self._cache_parsed
        try:
            raw_text = self.path.read_text(encoding='utf-8')
            value = json.loads(raw_text)
            if not isinstance(value, dict) or not isinstance(value.get('subjects'), dict) or not isinstance(value.get('announcements'), dict):
                raise ValueError('invalid inbox')
            # Persisted JSON is also untrusted. Validate once per file revision
            # and keep canonical public fields + parsed timestamps for fast reads.
            subjects = {}
            for key, record in list(value['subjects'].items())[-100:]:
                if not isinstance(key, str) or not re.fullmatch(r'[a-f0-9]{64}', key) or not isinstance(record, dict):
                    continue
                cursor = record.get('cursor', 0)
                entries = self._parse_stored_entries(record.get('events'), account=True)
                subjects[key] = {
                    'cursor': cursor if type(cursor) is int and 0 <= cursor <= 2**53 - 1 else 0,
                    'entries': entries,
                }
            announcements = {
                channel: self._parse_stored_entries(value['announcements'].get(channel), account=False, channel=channel)
                for channel in ('stable', 'test')
            }
            parsed = {'subjects': subjects, 'announcements': announcements}
        except OSError:
            # Transient read error (e.g. AV lock) must never poison the cache.
            self._cache_stat = None
            self._cache_parsed = None
            return self._empty_parsed()
        except (ValueError, TypeError, AttributeError):
            parsed = self._empty_parsed()
        try:
            after = self.path.stat()
            if (after.st_mtime_ns, after.st_size, after.st_ino) == sig:
                self._cache_stat = sig
                self._cache_parsed = parsed
            else:
                self._cache_stat = None
                self._cache_parsed = None
        except OSError:
            self._cache_stat = None
            self._cache_parsed = None
        return parsed

    def _read(self):
        parsed = self._load_parsed()
        now = datetime.now(timezone.utc).timestamp()
        subjects = {
            key: {
                'cursor': record['cursor'],
                'events': [
                    dict(public)
                    for created_ts, expires_ts, public in record['entries']
                    if created_ts <= now + 300 and expires_ts > now
                ],
            }
            for key, record in parsed['subjects'].items()
        }
        announcements = {
            channel: [
                dict(public)
                for created_ts, expires_ts, public in entries
                if created_ts <= now + 300 and expires_ts > now
            ]
            for channel, entries in parsed['announcements'].items()
        }
        return {'subjects': subjects, 'announcements': announcements}

    def _write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        name = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=self.path.parent, delete=False) as stream:
                name = stream.name
                json.dump(data, stream, ensure_ascii=False)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(name, self.path)
            self._cache_stat = None
            self._cache_parsed = None
        finally:
            if name and os.path.exists(name):
                os.unlink(name)

    def cursor(self, subject):
        with self.lock:
            value = self._load_parsed()['subjects'].get(subject, {}).get('cursor', 0)
            return value if type(value) is int and value >= 0 else 0

    @classmethod
    def _parse_stored_entries(cls, raw, *, account, channel=None):
        entries = []
        if not isinstance(raw, list):
            return entries
        for item in raw[:50]:
            if not isinstance(item, dict):
                continue
            candidate = {**item, 'event_id': item.get('event_id')}
            if not account:
                candidate.update(id=item.get('event_id'), published_at=item.get('created_at'))
            try:
                created_ts, expires_ts, public = cls._parse_notice_fields(candidate, account=account)
                if account or public['channel'] == channel:
                    entries.append((created_ts, expires_ts, public))
            except (ValueError, TypeError, OverflowError):
                continue
        return entries

    @classmethod
    def _stored_events(cls, raw, *, account, now, channel=None):
        return [
            dict(public)
            for created_ts, expires_ts, public in cls._parse_stored_entries(raw, account=account, channel=channel)
            if created_ts <= now + 300 and expires_ts > now
        ]

    @staticmethod
    def _parse_notice_fields(item, *, account: bool) -> tuple[float, float, dict]:
        if not isinstance(item, dict):
            raise ValueError('invalid notice')
        kind = item.get('kind')
        allowed = {'credits_granted', 'subscription_updated'} if account else {'software_update'}
        if kind not in allowed:
            raise ValueError('invalid notice kind')
        created = item.get('created_at' if account else 'published_at')
        expires = item.get('expires_at')
        created_ts = _time(created)
        expires_ts = _time(expires)
        if expires_ts < created_ts:
            raise ValueError('invalid notice lifetime')
        identifier = item.get('event_id') if account else item.get('id')
        if not isinstance(identifier, str) or not re.fullmatch(r'[a-f0-9]{64}' if account else r'[A-Za-z0-9_.:-]{1,128}', identifier):
            raise ValueError('invalid notice id')
        for field, maximum in (('title', 80), ('message', 500)):
            if not isinstance(item.get(field), str) or len(item[field]) > maximum:
                raise ValueError('invalid notice copy')
        public = {'event_id': identifier, 'kind': kind, 'title': item['title'], 'message': item['message'],
                  'created_at': created, 'expires_at': expires}
        if not account:
            if item.get('channel') not in {'stable', 'test'} or not re.fullmatch(r'\d+\.\d+\.\d+', str(item.get('version', ''))):
                raise ValueError('invalid announcement version')
            if not release_url(item.get('url')):
                raise ValueError('invalid announcement URL')
            public.update(channel=item['channel'], version=item['version'], url=item['url'])
        return created_ts, expires_ts, public

    @classmethod
    def _notice(cls, item, *, account: bool, now: float):
        created_ts, expires_ts, public = cls._parse_notice_fields(item, account=account)
        if created_ts > now + 300:
            raise ValueError('invalid notice lifetime')
        if expires_ts <= now:
            return None
        return public

    def accept_account(self, subject, response, *, now=None):
        now = datetime.now(timezone.utc).timestamp() if now is None else now
        if not isinstance(subject, str) or not re.fullmatch(r'[a-f0-9]{64}', subject) or not isinstance(response, dict) or response.get('ok') is not True:
            raise ValueError('invalid notice response')
        cursor, raw = response.get('cursor'), response.get('events')
        if type(cursor) is not int or not 0 <= cursor <= 2**53-1 or not isinstance(raw, list) or len(raw) > 50:
            raise ValueError('invalid notice response')
        with self.lock, metadata_lock(self.path):
            data = self._read(); previous = data['subjects'].get(subject, {'cursor': 0, 'events': []})
            old_cursor = previous['cursor']
            if cursor < old_cursor:
                raise ValueError('stale account notices')
            seen = {item['event_id'] for item in previous.get('events', [])}
            fresh, ids = [], set()
            for item in raw:
                sequence = item.get('id') if isinstance(item, dict) else None
                if type(sequence) is not int or not old_cursor < sequence <= cursor or sequence in ids:
                    raise ValueError('invalid notice sequence')
                ids.add(sequence)
                public = self._notice(item, account=True, now=now)
                if public and public['event_id'] not in seen:
                    fresh.append(public); seen.add(public['event_id'])
            data['subjects'][subject] = {'cursor': cursor, 'events': [*fresh, *previous.get('events', [])][:50]}
            self._write(data)
            return fresh

    def accept_announcements(self, channel, response, current_version, *, now=None):
        now = datetime.now(timezone.utc).timestamp() if now is None else now
        raw = response.get('events') if isinstance(response, dict) and response.get('ok') is True else None
        if channel not in {'stable', 'test'} or not isinstance(raw, list) or len(raw) > 50:
            raise ValueError('invalid announcement response')
        with self.lock, metadata_lock(self.path):
            data = self._read(); previous = data['announcements'].get(channel, [])
            seen = {item['event_id'] for item in previous}; fresh = []
            if not re.fullmatch(r'\d+\.\d+\.\d+', str(current_version)):
                raise ValueError('invalid current version')
            current = tuple(map(int, current_version.split('.')))
            for item in raw:
                public = self._notice(item, account=False, now=now)
                if public and public['channel'] != channel:
                    raise ValueError('announcement channel mismatch')
                if public and tuple(map(int, public['version'].split('.'))) > current and public['event_id'] not in seen:
                    fresh.append(public); seen.add(public['event_id'])
            data['announcements'][channel] = [*fresh, *previous][:50]
            self._write(data)
            return fresh

    def snapshot(self, subject, channel, current_version=None):
        with self.lock:
            data = self._read()
            updates = data['announcements'].get(channel, [])
            if current_version is not None:
                if not re.fullmatch(r'\d+\.\d+\.\d+', str(current_version)):
                    raise ValueError('invalid current version')
                current = tuple(map(int, current_version.split('.')))
                updates = [item for item in updates if tuple(map(int, item['version'].split('.'))) > current]
            return {'ok': True, 'events': data['subjects'].get(subject, {}).get('events', [])[:20],
                    'updates': updates[:20]}
