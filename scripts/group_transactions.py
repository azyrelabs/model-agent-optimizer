#!/usr/bin/env python3
"""Групповые локальные транзакции: манифест, журнал, компенсация и ручное восстановление."""
import argparse
import json
import os
import re
import stat
from pathlib import Path
import optimizer as o
import client_adapters as ca

MAX_FILES = 50
HEX = re.compile(r'[0-9a-f]{64}\Z')


def digest_id(value):
    o.check(isinstance(value, str) and HEX.fullmatch(value), 'Ожидается SHA256 идентификатор')
    return value


def directory(state, create=False):
    d = o.under(state, 'group-transactions')
    if create:
        d.mkdir(mode=0o700, exist_ok=True)
        o.sync_directory(state)
    if d.exists():
        o.check(d.is_dir() and not d.is_symlink() and (os.name == 'nt' or not d.stat().st_mode & 0o077), 'Журнал должен находиться в приватном каталоге')
    return d


def manifest(state, gid, root):
    gid = digest_id(gid)
    m = o.read(o.under(directory(state), gid + '.manifest.json'))
    o.check(o.sha(o.encoded(m)) == gid and m['root'] == str(root) and m['schema_version'] == 1, 'Неверный манифест или корень')
    return m


def journal_path(state, gid):
    return o.under(directory(state), digest_id(gid) + '.journal.json')


def journal(state, gid):
    p = journal_path(state, gid)
    if not p.exists():
        return {'id': gid, 'phase': 'prepared', 'attempted': 0, 'direction': None}
    envelope = o.read(p)
    j = envelope['journal']
    o.check(o.sha(o.encoded(j)) == envelope['sha256'] and j['id'] == gid, 'Журнал повреждён; требуется ручная диагностика')
    o.check(j['phase'] in ('running', 'committed', 'rolled_back', 'aborted') and j['direction'] in ('apply', 'rollback') and type(j['attempted']) is int and j['attempted'] >= 0, 'Некорректное состояние журнала')
    return j


def persist(state, gid, j):
    o.atomic(journal_path(state, gid), o.encoded({'journal': j, 'sha256': o.sha(o.encoded(j))}))


def file_state(root, state, rel):
    p = o.under(root, rel)
    o.check(not p.resolve().is_relative_to(state), 'Нельзя менять файлы состояния')
    s = p.stat()
    o.check(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 5_000_000, 'Ожидается обычный файл без жёстких ссылок допустимого размера')
    o.check(not s.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX), 'Специальные права файла не поддерживаются')
    if hasattr(os, 'geteuid'):
        o.check(s.st_uid == os.geteuid(), 'Файл должен принадлежать текущему пользователю')
    b = p.read_bytes()
    return p, o.sha(b), stat.S_IMODE(s.st_mode)


def component(root, state, ref):
    kind = ref['kind']; pid = digest_id(ref['id'])
    o.check(kind in ('adapter', 'json'), 'Неизвестный тип плана')
    d = 'adapter-transactions' if kind == 'adapter' else 'transactions'
    p = o.read(o.under(state, f'{d}/{pid}.json'))
    o.check(o.sha(o.encoded(p)) == pid and p['root'] == str(root), 'Нарушена целостность плана или не совпадает корень')
    rel = p['path']
    if kind == 'adapter':
        o.check(p['profile'] in ca.PROFILES and ca.profile_path(p['profile'], rel) and ca.file_format(p['profile'], rel) == p['format'], 'Недопустимый профиль или путь адаптера')
        ca.scope_check(root,p['profile'],rel)
        parser = lambda t: ca.load(t, p['format'])
    else:
        o.target(root, rel)
        parser = o.parse
    for side in ('before', 'after'):
        text = p[side + '_text']
        o.check(o.sha(text.encode()) == p[side + '_sha256'], 'Повреждены байты плана')
        o.clean(parser(text)); o.check(not o.TOKEN.search(text), 'Содержимое с признаками секрета отклонено')
    o.check(p['before_sha256'] != p['after_sha256'], 'Пустой план')
    return p


def load_entries(root, state, m):
    rows = []
    seen = set()
    o.check(1 <= len(m['files']) <= MAX_FILES, 'Недопустимый размер группы')
    for row in m['files']:
        p = component(root, state, row)
        path, _, _ = file_state(root, state, p['path'])
        o.check(str(path) not in seen and row['path'] == str(path.relative_to(root)) and row['before_sha256'] == p['before_sha256'] and row['after_sha256'] == p['after_sha256'], 'Дублирующийся или несовпадающий файл')
        seen.add(str(path)); rows.append((row, p))
    return rows


def prepare(a, root, state):
    req = o.clean(o.read(a.input))
    o.check(req.get('backup_consent') is True, 'Требуется согласие на локальное резервирование и групповой план')
    refs = req['plans']
    o.check(isinstance(refs, list) and 1 <= len(refs) <= MAX_FILES, 'Укажите от 1 до 50 планов')
    files = []; seen = set()
    for ref in refs:
        p = component(root, state, ref)
        path, h, mode = file_state(root, state, p['path'])
        o.check('mode' not in p or mode==p['mode'], 'Права файла изменились после подготовки плана')
        o.check(str(path) not in seen and h == p['before_sha256'], 'Дублирующийся файл или исходная конфигурация изменилась')
        seen.add(str(path))
        files.append({'kind': ref['kind'], 'id': ref['id'], 'path': str(path.relative_to(root)), 'before_sha256': h, 'after_sha256': p['after_sha256'], 'mode': mode})
    m = {'schema_version': 1, 'root': str(root), 'files': files, 'compensate_on_failure': True}
    gid = o.sha(o.encoded(m)); d = directory(state, True); dst = o.under(d, gid + '.manifest.json')
    if dst.exists():
        o.check(manifest(state, gid, root) == m, 'Нарушена целостность манифеста')
    else:
        o.atomic(dst, o.encoded(m))
    return show(root, state, gid, m, load_entries(root, state, m), False)


def sides(rollback):
    return ('after', 'before') if rollback else ('before', 'after')


def check_snapshot(root, state, rows, side):
    for row, p in rows:
        _, h, mode = file_state(root, state, row['path'])
        o.check(h == p[side + '_sha256'] and mode == row['mode'], 'Файл или его права изменились; группа не может быть записана')


def show(root, state, gid, m, rows, rollback):
    old, new = sides(rollback)
    check_snapshot(root, state, rows, old)
    changes = []
    for row, p in rows:
        if row['kind'] == 'adapter':
            delta = ca.preview(p, row['id'], 'preview', rollback)['diff']
        else:
            delta = o.diff(o.parse(p[old+'_text']), o.parse(p[new+'_text']))
        changes.append({'path': row['path'], 'kind': row['kind'], 'diff': delta})
    return {'id': gid, 'direction': 'rollback' if rollback else 'apply', 'status': journal(state, gid)['phase'], 'files': changes, 'compensate_on_failure': True, 'runtime_verified': False}


def replace(root, state, row, p, old, new):
    path, h, mode = file_state(root, state, row['path'])
    o.check(h == p[old+'_sha256'] and mode == row['mode'], 'Конфликт перед записью файла')
    o.atomic(path, p[new+'_text'].encode(), mode)
    _, h, mode = file_state(root, state, row['path'])
    o.check(h == p[new+'_sha256'] and mode == row['mode'], 'Проверка записанного файла не пройдена')


def recovery_snapshot(root, state, gid, rows, j):
    o.check(j['phase'] == 'running' and j['attempted'] <= len(rows), 'Нет прерванной операции или журнал повреждён')
    old, new = sides(j['direction'] == 'rollback')
    # Проверяем ВСЕ файлы до компенсации, не трогаем чужие изменения.
    snapshot = []; restore = []
    for i, (row, p) in enumerate(rows):
        _, h, mode = file_state(root, state, row['path'])
        allowed = {p[old+'_sha256'], p[new+'_sha256']} if i < j['attempted'] else {p[old+'_sha256']}
        o.check(h in allowed and mode == row['mode'], 'Обнаружено внешнее изменение; восстановление остановлено без перезаписи')
        snapshot.append({'path': row['path'], 'sha256': h, 'mode': mode})
        if h == p[new+'_sha256']:
            restore.append(i)
    token = o.sha(o.encoded({'journal': j, 'files': snapshot}))
    changes = []
    for i in reversed(restore):
        row, p = rows[i]
        if row['kind'] == 'adapter':
            delta = ca.preview(p, row['id'], 'preview', j['direction'] == 'apply')['diff']
        else:
            delta = o.diff(o.parse(p[new+'_text']), o.parse(p[old+'_text']))
        changes.append({'path': row['path'], 'diff': delta})
    return token, restore, changes


def compensate(root, state, gid, rows, j, expected=None):
    token, restore, _ = recovery_snapshot(root, state, gid, rows, j)
    if expected is not None:
        o.check(token == expected, 'Требуется точный ID актуального предпросмотра восстановления')
    old, new = sides(j['direction'] == 'rollback')
    for i in reversed(restore):
        row, p = rows[i]; replace(root, state, row, p, new, old)
    check_snapshot(root, state, rows, old)
    j = dict(j, phase='aborted' if j['direction'] == 'apply' else 'committed', last_result='compensated', finished_at=o.now().isoformat())
    persist(state, gid, j)
    return {'id': gid, 'status': j['phase'], 'result': 'compensated', 'runtime_verified': False}


def execute(a, root, state, gid, rows, j, rollback):
    o.check(a.approve == gid, 'Требуется точный ID согласованной группы')
    o.check(j['phase'] == ('committed' if rollback else 'prepared'), 'Операция недопустима в текущем состоянии группы')
    old, new = sides(rollback); check_snapshot(root, state, rows, old)
    j = {'id': gid, 'phase': 'running', 'direction': 'rollback' if rollback else 'apply', 'attempted': 0, 'started_at': o.now().isoformat()}
    persist(state, gid, j)
    try:
        for i, (row, p) in enumerate(rows):
            j = dict(j, attempted=i+1)
            persist(state, gid, j)  # запись намерения ДО замены файла
            replace(root, state, row, p, old, new)
        check_snapshot(root, state, rows, new)
        persist(state, gid, dict(j, phase='rolled_back' if rollback else 'committed', last_result='success', finished_at=o.now().isoformat()))
    except Exception:
        # Компенсация входит в явно одобренную операцию. При конфликте журнал остаётся running.
        try:
            current = journal(state, gid)
            if current['phase'] == 'running':
                compensate(root, state, gid, rows, current)
        except Exception:
            raise ValueError('Группа не завершена; компенсация не гарантирована. Проверьте history и recover-preview; не перезаписывайте файлы вручную') from None
        raise ValueError('Групповая операция прервана; проверьте историю. Если компенсация завершена, исходное состояние восстановлено') from None
    return {'id': gid, 'status': 'rolled_back' if rollback else 'committed', 'files': len(rows), 'runtime_verified': False}


def history(root, state):
    d = directory(state); out = []
    for f in sorted(d.glob('*.manifest.json')) if d.exists() else []:
        gid = f.name.removesuffix('.manifest.json')
        m = o.read(f); o.check(o.sha(o.encoded(m)) == gid, 'Манифест повреждён')
        if m['root'] != str(root): continue
        j = journal(state, gid); files = []
        for row in m['files']:
            try:
                _, h, mode = file_state(root, state, row['path'])
                st = 'matches_before' if h == row['before_sha256'] else 'matches_after' if h == row['after_sha256'] else 'diverged'
                if mode != row['mode']: st = 'diverged'
            except (OSError, ValueError): st = 'missing_or_unreadable'
            files.append({'path': row['path'], 'state': st})
        out.append({'id': gid, 'phase': j['phase'], 'direction': j['direction'], 'attempted': j['attempted'], 'last_result': j.get('last_result'), 'files': files, 'runtime_verified': False})
    return out


def dispatch(a):
    root = o.safe_root(a.root); state = o.state_root(a.state, a.cmd == 'prepare')
    with o.project_lock(root, require=True):
        if a.cmd == 'history': return history(root, state)
        gid = getattr(a, 'id', None)
        if a.cmd not in ('recover', 'recover-preview'):
            o.no_pending_group(root, state)
        if a.cmd == 'prepare': return prepare(a, root, state)
        m = manifest(state, gid, root); rows = load_entries(root, state, m); j = journal(state, gid)
        if a.cmd in ('recover', 'recover-preview'):
            o.no_pending_group(root, state, except_id=gid)
            token, _, changes = recovery_snapshot(root, state, gid, rows, j)
            if a.cmd == 'recover-preview': return {'id': gid, 'approval_id': token, 'status': 'recovery_preview', 'files': changes, 'runtime_verified': False}
            return compensate(root, state, gid, rows, j, a.approve)
        rollback = a.cmd.startswith('rollback')
        if a.cmd in ('preview', 'rollback-preview'):
            o.check(j['phase'] == ('committed' if rollback else 'prepared'), 'Предпросмотр недопустим в текущем состоянии')
            return show(root, state, gid, m, rows, rollback)
        return execute(a, root, state, gid, rows, j, rollback)


def main():
    o.localize_cli()
    p = argparse.ArgumentParser(description=__doc__); sub = p.add_subparsers(dest='cmd', required=True, title='Команды')
    for cmd in ('prepare', 'preview', 'apply', 'rollback-preview', 'rollback', 'history', 'recover-preview', 'recover'):
        s = sub.add_parser(cmd, help={'recover-preview':'Предпросмотр восстановления после сбоя','recover':'Восстановить прерванную операцию'}.get(cmd, o.COMMAND_HELP.get(cmd)))
        for f in ('root','state') + (('input',) if cmd=='prepare' else () if cmd=='history' else ('id',)) + (('approve',) if cmd in ('apply','rollback','recover') else ()):
            s.add_argument('--'+f, required=True, help=o.ARG_HELP[f])
    a = p.parse_args()
    try: print(json.dumps(dispatch(a), ensure_ascii=False, indent=2, allow_nan=False))
    except (ValueError, KeyError, TypeError, OSError, AttributeError, RecursionError) as e:
        print(json.dumps({'error':str(e) if type(e) is ValueError else type(e).__name__}, ensure_ascii=False)); return 1
    return 0

if __name__ == '__main__': raise SystemExit(main())
