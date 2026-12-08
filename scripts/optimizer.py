#!/usr/bin/env python3
'Локальный автономный учёт и ограниченные транзакции JSON-конфигураций.'
import argparse
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from urllib.parse import urlsplit, parse_qsl

KINDS = ('preferences','resources','research','agents','workload','benchmark','decision')
TTL = {'resources':1,'research':30,'agents':1,'workload':7,'benchmark':30,'decision':30}
FIELDS = {'model','model_id','modelId','provider','reasoning_effort','model_reasoning_effort','reasoningEffort','thinking_budget','thinkingBudget','temperature','top_p','topP','max_tokens','max_output_tokens','maxTokens','context_window','timeout','cache','fallback_model','effort'}
SECRET = re.compile(r'(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|password|credential|secret|authorization|cookie|private[_-]?key|client[_-]?secret)')
TOKEN = re.compile(r"""(?i)(\bsk-[a-z0-9_-]{12,}|\bbearer\s+\S+|-----BEGIN .*PRIVATE KEY-----|\bgh[pousr]_[a-z0-9]{12,}|\b(?:api[_-]?key|access[_-]?token|password|client[_-]?secret)\s*[:=]\s*[\"']?[A-Za-z0-9_./+=-]{8,}|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\bAIza[A-Za-z0-9_-]{30,}|https?://[^/\s]+:[^/\s]+@|https?://[^\s]+\?[^\s]*(?:token|key|sig|auth)=)""")

def check(ok,msg):
    if not ok: raise ValueError(msg)

def pairs(items):
    out={}
    for k,v in items:
        check(k not in out,'Повторяющийся ключ JSON'); out[k]=v
    return out

def parse(data):
    return json.loads(data,object_pairs_hook=pairs,parse_constant=lambda x: (_ for _ in ()).throw(ValueError('Неконечное число JSON')))

def read(p):
    p=Path(p); check(p.is_file() and not p.is_symlink(),'Ожидается обычный входной файл'); check(p.stat().st_size<=5_000_000,'Превышен предел размера входных данных'); return parse(p.read_bytes())

def clean(x):
    if isinstance(x,dict):
        for k,v in x.items():
            check(not SECRET.search(k),'Ключ с признаками секрета отклонён'); clean(v)
    elif isinstance(x,list):
        for v in x: clean(v)
    elif isinstance(x,str): check(not TOKEN.search(x),'Значение с признаками секрета отклонено')
    elif isinstance(x,float): check(math.isfinite(x),'Неконечное число')
    return x

def now(): return dt.datetime.now(dt.timezone.utc)
def sha(b): return hashlib.sha256(b).hexdigest()
def encoded(x): return (json.dumps(x,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()
def ident(x):
    check(isinstance(x,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,119}',x) is not None,'Некорректный ID записи'); return x

def safe_root(p):
    p=Path(p).expanduser().absolute(); check(p.is_dir() and not p.is_symlink(),'Корень должен быть существующим каталогом'); return p.resolve()

def state_root(p,create=False):
    p=Path(p).expanduser().absolute()
    if create and not p.exists(): p.mkdir(mode=0o700,parents=False)
    p=safe_root(p)
    check(os.name=='nt' or not (p.stat().st_mode & 0o077),'Каталог состояния должен быть приватным (chmod 700)')
    if hasattr(os, 'geteuid'):
        check(p.stat().st_uid == os.geteuid(), 'Каталог состояния должен принадлежать текущему пользователю')
    return p

def under(root,relative):
    p=Path(relative); check(not p.is_absolute() and '..' not in p.parts,'Путь вне согласованной области')
    cur=root
    for part in p.parts:
        cur=cur/part; check(not cur.is_symlink(),'Символьная ссылка не разрешена')
    check(cur.resolve().is_relative_to(root),'Путь вне разрешённой области'); return cur

@contextmanager
def project_lock(root, require=False):
    # Блокировка одного корня для всех сотрудничающих процессов скилла.
    if os.name != 'posix':
        check(not require,'Групповой менеджер требует POSIX-блокировки; используйте штатную транзакцию клиента')
        yield
        return
    import fcntl
    fd=os.open(root,os.O_RDONLY | getattr(os,'O_DIRECTORY',0))
    try:
        try: fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise ValueError('Проект заблокирован другой операцией оптимизатора') from None
        yield
    finally: os.close(fd)

def no_pending_group(root,state,except_id=None):
    d=under(state,'group-transactions')
    if not d.exists(): return
    check(d.is_dir(),'Некорректный каталог журнала')
    for f in sorted(d.glob('*.journal.json')):
        env=read(f); j=env['journal']; gid=f.name.removesuffix('.journal.json')
        check(sha(encoded(j))==env['sha256'] and j['id']==gid and j['phase'] in ('running','committed','rolled_back','aborted'),'Журнал повреждён; операции записи заблокированы')
        m=read(under(d,gid+'.manifest.json'))
        check(sha(encoded(m))==gid,'Манифест повреждён; операции записи заблокированы')
        check(m['root']!=str(root) or j['phase']!='running' or gid==except_id,'Есть незавершённая группа; сначала выполните согласованное восстановление')

def no_committed_component(root, state, kind, pid):
    # Запрещаем обход согласованной групповой операции через отдельный план.
    d=under(state,'group-transactions')
    if not d.exists(): return
    for f in sorted(d.glob('*.journal.json')):
        env=read(f); j=env['journal']; gid=f.name.removesuffix('.journal.json')
        check(sha(encoded(j))==env['sha256'] and j['id']==gid,'Журнал повреждён; операции записи заблокированы')
        m=read(under(d,gid+'.manifest.json'))
        check(sha(encoded(m))==gid,'Манифест повреждён; операции записи заблокированы')
        if m['root']==str(root) and j['phase']=='committed':
            check(not any(r['kind']==kind and r['id']==pid for r in m['files']),
                  'План входит в применённую группу; используйте групповой откат')


def writable_mode(p):
    s=p.stat()
    check(stat.S_ISREG(s.st_mode) and s.st_nlink==1,'Требуется обычный файл без жёстких ссылок')
    check(not s.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX),'Специальные права файла не поддерживаются')
    if hasattr(os,'geteuid'):
        check(s.st_uid==os.geteuid(),'Файл должен принадлежать текущему пользователю')
    return stat.S_IMODE(s.st_mode)


def sync_directory(path):
    if os.name=='posix':
        fd=os.open(path,os.O_RDONLY | getattr(os,'O_DIRECTORY',0))
        try: os.fsync(fd)
        finally: os.close(fd)

def atomic(p,b,mode=0o600):
    fd,tmp=tempfile.mkstemp(prefix='.mao-',dir=p.parent)
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(b); f.flush(); os.chmod(tmp,mode); os.fsync(f.fileno())
        os.replace(tmp,p)
        sync_directory(p.parent)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

def diff(a,b,path=''):
    if isinstance(a,dict) and isinstance(b,dict):
        out=[]
        for k in sorted(a.keys()|b.keys()):
            q=path+'/'+k.replace('~','~0').replace('/','~1')
            if k not in a: out.append({'path':q,'change':'add','after':b[k]})
            elif k not in b: out.append({'path':q,'change':'remove','before':a[k]})
            else: out+=diff(a[k],b[k],q)
        return out
    return [] if type(a)==type(b) and a==b else [{'path':path or '/','change':'replace','before':a,'after':b}]

def discover(a):
    root=safe_root(a.root); hits=[]; truncated=False
    hints={'GigaCode CLI':['.gigacode/settings.json','.gigacode/agents','GIGACODE.md'], 'Claude Code':['.claude/settings.json','.claude/settings.local.json','.claude/agents','agents'], 'Codex':['.codex/config.toml','.codex/agents','config.toml'], 'OpenCode':['opencode.json','opencode.jsonc','.opencode/agents','.opencode/agent'], 'Cursor':['.cursor/agents','.cursor/rules'], 'Grok Build':['.grok/agents'], 'Roo Code':['.roomodes','.roo','settings/custom_modes.yaml','settings/custom_modes.json'], 'Cline':['.clinerules','.cline/agents','.cline/data/settings/agents'], 'Continue':['.continue/config.yaml','.continue/config.yml','.continue/config.json','.continue/agents'], 'OpenClaw':['openclaw.json','.openclaw/openclaw.json','.openclaw/agents']}
    if root.name == '.gigacode':
        hints = {'GigaCode CLI':['settings.json','agents','GIGACODE.md']}
    if root.name == '.claude': hints={'Claude Code':['settings.json','settings.local.json','agents']}
    if root.name == '.codex': hints={'Codex':['config.toml','agents']}
    if root.name == '.continue': hints={'Continue':['config.yaml','config.yml','config.json']}
    if root.name == '.cline': hints={'Cline':['agents','data/settings/agents']}
    for client,paths in hints.items():
        for rel in paths:
            try: p=under(root,rel)
            except ValueError: continue
            if not p.exists(): continue
            hits.append({'client_hint':client,'path':rel,'type':'directory' if p.is_dir() else 'file'})
            if p.is_dir():
                seen=0
                for base,dirs,files in os.walk(p,followlinks=False):
                    dirs[:]=sorted(d for d in dirs if not (Path(base)/d).is_symlink() and len(Path(base).relative_to(p).parts)<4)
                    for f in sorted(files):
                        seen+=1
                        if seen>500: truncated=True; break
                        q=Path(base)/f
                        if not q.is_symlink() and q.suffix.lower() in {'.md','.toml','.json','.jsonc','.yaml','.yml'}: hits.append({'client_hint':client,'path':str(q.relative_to(root)),'type':'candidate'})
                    if seen>500: break
    return {'root':str(root),'candidates':hits,'truncated':truncated,'effective_config_verified':False}

def records(root,kind):
    d=under(root,kind); return [read(p) for p in sorted(d.glob('*.json')) if p.is_file() and not p.is_symlink()] if d.is_dir() else []

def save(a):
    root=state_root(a.state,True); data=clean(read(a.input)); check(isinstance(data,dict),'Запись должна быть объектом')
    if a.kind=='preferences':
        check(data.get('speed_weight',0)==0,'Вес скорости должен быть нулевым'); data['speed_weight']=0
    if a.kind=='research':
        for k in ('source_url','model_id','checked_at','claim','evidence_type'): check(isinstance(data.get(k),str) and data[k].strip(),'Отсутствуют метаданные исследования: '+k)
        validate_source_url(data['source_url'])
        check(data['evidence_type'] in ('OFFICIAL','MEASURED','DERIVED','EXTRAPOLATED','QUALITATIVE','UNKNOWN'),'Некорректный тип доказательства')
    if 'ttl_days' in data: check(type(data['ttl_days']) is int and data['ttl_days']>0,'Некорректный TTL')
    if 'checked_at' in data: timestamp(data['checked_at'])
    d=under(root,a.kind); d.mkdir(mode=0o700,exist_ok=True); p=under(d,ident(a.id)+'.json')
    check(not p.exists() or a.kind in ('preferences','resources','agents','workload'),'Используйте новый ID для исторических записей')
    record={'schema_version':1,'id':a.id,'kind':a.kind,'saved_at':now().isoformat(),'data':data}; atomic(p,encoded(record)); return record

def validate_source_url(value):
    # URL исследования — данные, не команда загрузки. Отсекаем ссылки с учётными данными.
    check(not any(ord(c)<32 or ord(c)==127 for c in value),'Некорректный URL источника')
    u=urlsplit(value)
    check(u.scheme in ('http','https') and u.hostname and u.username is None and u.password is None,'Некорректный или приватный URL источника')
    keys=[k for k,_ in parse_qsl(u.query,keep_blank_values=True)]
    check(not any(SECRET.search(k) or re.search(r'(?i)(^|[-_])(token|key|sig|signature|auth|credential|code)([-_]|$)',k) for k in keys),'URL с признаками секрета отклонён')
    check(not TOKEN.search(u.fragment),'URL с признаками секрета отклонён')

def timestamp(s):
    t=dt.datetime.fromisoformat(s.replace('Z','+00:00')); check(t.tzinfo is not None,'Временная метка должна содержать часовой пояс'); return t

def freshness(a):
    root=state_root(a.state); result=[]
    for k in KINDS:
        for r in records(root,k):
            d=r['data']; ttl=d.get('ttl_days',TTL.get(k)); checked=d.get('checked_at'); age=(now()-timestamp(checked)).total_seconds()/86400 if checked else None
            status='not_applicable' if ttl is None else 'unknown' if age is None or age<0 else 'stale' if age>=ttl else 'fresh'
            result.append({'kind':k,'id':r['id'],'age_days':round(age,2) if age is not None else None,'ttl_days':ttl,'status':status})
    return result

def num(x):
    check(type(x) in (int,float) and math.isfinite(x) and x>=0,'Ожидается конечное неотрицательное число'); return x

def workload(a):
    data=clean(read(a.input)); pools=defaultdict(list)
    for row in data['rows']:
        key=tuple(row[k] for k in ('scenario','pool','window','unit')); calls=row.get('calls'); per=row.get('units_per_call')
        total=None if calls is None or per is None else num(calls)*num(per)
        pools[key].append((row['agent'],total))
    result=[]
    for key,rows in sorted(pools.items()):
        known=sum(v for _,v in rows if v is not None); unknown=[n for n,v in rows if v is None]
        result.append(dict(zip(('scenario','pool','window','unit'),key),known_subtotal=known,total=None if unknown else known,unknown_agents=unknown))
    return result

def graph(a):
    data=clean(read(a.input)); roots=data['roots']; edges=data['edges']; check(isinstance(roots,dict),'Поле roots должно сопоставлять агентам число прямых вызовов')
    nodes=set(roots); outgoing=defaultdict(list); incoming=defaultdict(int)
    for e in edges:
        src,dst=e['caller'],e['callee']; rate=num(e['calls_per_call']); nodes.update((src,dst)); outgoing[src].append((dst,rate)); incoming[dst]+=1
    pending=sorted(n for n in nodes if incoming[n]==0); counts={n:num(roots.get(n,0)) for n in nodes}; visited=[]
    while pending:
        n=pending.pop(0); visited.append(n)
        for dst,rate in outgoing[n]:
            counts[dst]+=counts[n]*rate; incoming[dst]-=1
            if incoming[dst]==0: pending.append(dst)
    check(len(visited)==len(nodes),'Обнаружен цикл: укажите ограниченное или измеренное развёрнутое число вызовов')
    return {'scenario':data.get('scenario','unspecified'),'calls_by_agent':counts,'assumption':'Ациклический граф; явное ожидаемое число вызовов на родительский вызов, включая повторы, если они указаны.'}

def history(a):
    root=safe_root(a.root); state=state_root(a.state); d=under(state,'transactions'); results=[]
    for p in sorted(d.glob('*.json')) if d.is_dir() else []:
        plan=read(p); pid=p.stem; check(sha(encoded(plan))==pid,'Нарушена целостность транзакции')
        if plan['root']!=str(root): continue
        try:
            h=sha(target(root,plan['path']).read_bytes()); status='matches_after' if h==plan['after_sha256'] else 'matches_before' if h==plan['before_sha256'] else 'diverged'
        except (ValueError,OSError): status='missing_or_unreadable'
        results.append({'id':pid,'path':plan['path'],'current_state':status,'note':'Совпадение байтов не доказывает загрузку в клиенте или факт отката.'})
    return results

def benchmark(a):
    data=clean(read(a.input)); groups=defaultdict(dict)
    for r in data['runs']:
        key=(r['task_id'],r['repetition']); group=groups[r['candidate_id']]; check(key not in group,'Повторяющаяся комбинация кандидата, задачи и повтора'); check(type(r['passed']) is bool,'Поле passed должно быть логическим'); group[key]=r
    check(bool(groups),'Нет запусков'); matched=set.intersection(*(set(g) for g in groups.values())); result=[]
    for name,g in sorted(groups.items()):
        rows=[g[k] for k in sorted(matched)]; costs=[r.get('cost_usd') for r in rows]; known=sum(num(c) for c in costs if c is not None)
        result.append({'candidate_id':name,'matched_runs':len(rows),'unmatched_runs':len(g)-len(rows),'passes':sum(r['passed'] for r in rows),'pass_rate':sum(r['passed'] for r in rows)/len(rows) if rows else None,'known_cost_usd':known,'total_cost_usd':known if all(c is not None for c in costs) and rows else None})
    return {'results':result,'warning':'Только описательные результаты сопоставимых запусков; статистическая значимость не утверждается. Принимающий ИИ должен проверить одинаковые задачи и среду.'}

def target(root,relative):
    p=under(root,relative); check(p.suffix=='.json' and p.is_file() and p.stat().st_nlink==1 and p.stat().st_size<=5_000_000,'Допустимы только существующие простые JSON-файлы в согласованном корне'); return p

def prepare(a):
    root=safe_root(a.root); state=state_root(a.state,True); req=clean(read(a.input)); p=target(root,req['path']); check(not p.resolve().is_relative_to(state),'Нельзя менять файлы состояния'); mode=writable_mode(p); before=p.read_bytes(); check(sha(before)==req['expected_sha256'],'Хеш исходного файла изменился')
    old=clean(parse(before)); check(isinstance(old,dict),'Ожидается объект JSON'); new=parse(before); edits=req['edits']; check(isinstance(edits,list) and edits,'Нет правок')
    used=set()
    for edit in edits:
        ptr=edit['path']; check(isinstance(ptr,str) and ptr.startswith('/') and not re.search(r'~(?![01])',ptr),'Некорректный JSON Pointer'); parts=[s.replace('~1','/').replace('~0','~') for s in ptr[1:].split('/')]; check(parts[-1] in FIELDS and ptr not in used,'Неподдерживаемое или повторяющееся поле'); used.add(ptr)
        obj=new
        for k in parts[:-1]: check(isinstance(obj,dict) and k in obj,'Неизвестный путь к объекту'); obj=obj[k]
        k=parts[-1]; check(isinstance(obj,dict) and k in obj,'Изменять можно только существующие поля'); v=edit['value']; check(not isinstance(v,(dict,list)) and not isinstance(obj[k],(dict,list)),'Допустимы только скалярные поля'); obj[k]=v
    changes=diff(old,new); check(changes,'Фактических изменений нет'); after=encoded(new); plan={'root':str(root),'path':req['path'],'before_text':before.decode('utf-8'),'after_text':after.decode('utf-8'),'before_sha256':sha(before),'after_sha256':sha(after),'mode':mode,'diff':changes}; pid=sha(encoded(plan)); d=under(state,'transactions'); d.mkdir(mode=0o700,exist_ok=True); f=under(d,pid+'.json'); check(not f.exists(),'План уже существует'); atomic(f,encoded(plan)); return {'id':pid,'diff':changes,'status':'prepared','path':req['path']}

def transaction(a):
    root=safe_root(a.root); state=state_root(a.state)
    with project_lock(root):
        no_pending_group(root,state)
        no_committed_component(root,state,'json',a.id)
        return _transaction(a)

def _transaction(a):
    root=safe_root(a.root); state=state_root(a.state); pid=ident(a.id); plan=read(under(state,'transactions/'+pid+'.json')); check(sha(encoded(plan))==pid and plan['root']==str(root),'Нарушена целостность плана или не совпадает проект'); p=target(root,plan['path']); check(not p.resolve().is_relative_to(state),'Нельзя менять файлы состояния'); mode=writable_mode(p); check(mode==plan['mode'],'Права файла изменились; обновите план'); rollback=a.cmd!='apply'; expected=plan['after_sha256' if rollback else 'before_sha256']; check(sha(p.read_bytes())==expected,'Конфигурация изменилась; перезапись запрещена'); b=plan['before_text' if rollback else 'after_text'].encode(); check(sha(b)==plan['before_sha256' if rollback else 'after_sha256'],'Резервная копия повреждена'); clean(parse(b)); changes=diff(parse(p.read_bytes()),parse(b));
    if a.cmd=='rollback-preview': return {'id':pid,'path':plan['path'],'diff':changes,'status':'preview'}
    check(a.approve==pid,'Требуется точный ID согласованного плана'); check(sha(p.read_bytes())==expected and writable_mode(p)==mode,'Конфигурация или права изменились'); atomic(p,b,mode); check(sha(p.read_bytes())==sha(b),'Хеш после записи не совпадает'); return {'id':pid,'path':plan['path'],'status':'restored' if rollback else 'saved','runtime_verified':False}

# Русская справка CLI; имена команд, флагов и машинных полей не меняются.
COMMAND_HELP = {
    'discover':'Найти признаки конфигураций', 'scan':'Найти определения агентов',
    'profiles':'Показать реализованные профили адаптеров', 'save':'Сохранить запись состояния',
    'list':'Перечислить записи', 'freshness':'Проверить актуальность записей',
    'compare':'Сравнить JSON-снимки', 'workload':'Рассчитать суммарную нагрузку',
    'graph':'Развернуть ациклический граф вызовов', 'history':'Просмотреть историю транзакций',
    'benchmark-summary':'Свести результаты сопоставимых тестов',
    'prepare':'Подготовить план изменения без записи конфигурации', 'preview':'Показать план изменения',
    'apply':'Применить согласованный план', 'rollback-preview':'Показать план отката',
    'rollback':'Восстановить исходную конфигурацию по согласованному плану',
}
ARG_HELP = {
    'root':'Согласованный корень проекта или конфигурации', 'state':'Приватный каталог состояния',
    'kind':'Вид записи', 'id':'Идентификатор записи или плана', 'input':'Путь к входному JSON-файлу',
    'before':'Исходный JSON-снимок', 'after':'Предлагаемый JSON-снимок',
    'approve':'Точный идентификатор согласованного плана',
}

def localize_cli():
    # Перевод стандартных элементов argparse только в процессе CLI.
    original = argparse._
    messages = {
        'usage: ':'Использование: ', 'positional arguments':'Позиционные аргументы',
        'options':'Параметры', 'optional arguments':'Параметры',
        'show this help message and exit':'Показать справку и выйти',
        '%(prog)s: error: %(message)s\n':'%(prog)s: ошибка: %(message)s\n',
        'the following arguments are required: %s':'Обязательные аргументы не указаны: %s',
        'unrecognized arguments: %s':'Неизвестные аргументы: %s',
        'expected one argument':'Ожидается один аргумент',
        'invalid choice: %(value)r (choose from %(choices)s)':'Недопустимый вариант: %(value)r (допустимые: %(choices)s)',
    }
    argparse._ = lambda msg: messages.get(msg, original(msg))

def main():
    localize_cli(); parser=argparse.ArgumentParser(description=__doc__); sub=parser.add_subparsers(dest='cmd',required=True,title='Команды')
    specs={'discover':('root',),'save':('state','kind','id','input'),'list':('state','kind'),'freshness':('state',),'compare':('before','after'),'workload':('input',),'graph':('input',),'history':('root','state'),'benchmark-summary':('input',),'prepare':('root','state','input'),'apply':('root','state','id','approve'),'rollback-preview':('root','state','id'),'rollback':('root','state','id','approve')}
    for name,keys in specs.items():
        p=sub.add_parser(name,help=COMMAND_HELP[name],description=COMMAND_HELP[name])
        for k in keys: p.add_argument('--'+k,required=True,choices=KINDS if k=='kind' else None,help=ARG_HELP[k])
    a=parser.parse_args(); funcs={'discover':discover,'save':save,'list':lambda a:records(state_root(a.state),a.kind),'freshness':freshness,'compare':lambda a:diff(clean(read(a.before)),clean(read(a.after))),'workload':workload,'graph':graph,'history':history,'benchmark-summary':benchmark,'prepare':prepare,'apply':transaction,'rollback-preview':transaction,'rollback':transaction}
    try: print(json.dumps(funcs[a.cmd](a),ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError,TypeError,KeyError,OSError) as exc:
        # Не выводим произвольные входные значения и фрагменты разбираемых файлов.
        print(json.dumps({'error':str(exc) if type(exc) is ValueError else type(exc).__name__},ensure_ascii=False)); return 1
    return 0

if __name__=='__main__': raise SystemExit(main())
