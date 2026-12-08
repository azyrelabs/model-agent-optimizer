#!/usr/bin/env python3
'Безопасные ограниченные локальные адаптеры клиентов. Без сети, дочерних процессов и вызовов моделей.'
import argparse
import copy
import json
import re
import stat
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
import optimizer as o

# Явные профили схем, а не предположения о поддержке установленной версией.
PROFILES = {
 'continue-yaml': {'format':'yaml','fields':{'model':'model','temperature':'defaultCompletionOptions.temperature','top_p':'defaultCompletionOptions.topP','max_output_tokens':'defaultCompletionOptions.maxTokens','context_length':'defaultCompletionOptions.contextLength','reasoning':'defaultCompletionOptions.reasoning','thinking_budget':'defaultCompletionOptions.reasoningBudgetTokens'},'source':'https://docs.continue.dev/reference'},
 'continue-json': {'format':'jsonc','fields':{'model':'model','temperature':'completionOptions.temperature','top_p':'completionOptions.topP','max_output_tokens':'completionOptions.maxTokens','context_length':'contextLength'},'source':'https://docs.continue.dev/reference/json-reference'},
 'cline-sdk': {'format':'frontmatter','fields':{'model':'modelId','provider':'providerId'},'source':'https://github.com/cline/sdk-skill/blob/main/skill/cline-sdk/references/multi-agent/REFERENCE.md'},
 'cline-squad': {'format':'frontmatter','fields':{'model':'modelId','provider':'providerId'},'source':'https://github.com/cline/cline/blob/main/sdk/examples/plugins/agents-squad/README.md'},
 'gigacode-cli': {'format':'frontmatter','fields':{'model':'model'},'source':'https://gitverse.ru/docs/ai/ai-assistant-gigacode/gigacode-cli/subagents'},
 'claude-code': {'format':'frontmatter','fields':{'model':'model','effort':'effort'},'source':'https://code.claude.com/docs/en/sub-agents'},
 'cursor-grok': {'format':'frontmatter','fields':{'model':'model'},'source':'https://docs.grok.com/build/agents-window/subagents'},
 'codex': {'format':'toml','fields':{'model':'model','effort':'model_reasoning_effort','verbosity':'model_verbosity','reasoning_summary':'model_reasoning_summary'},'source':'https://learn.chatgpt.com/docs/agent-configuration/subagents'},
 'opencode-v1': {'format':'jsonc','fields':{'model':'model','variant':'variant','temperature':'temperature','top_p':'top_p'},'source':'https://opencode.ai/docs/migrate-v1/'},
 'opencode-v2': {'format':'jsonc','fields':{'model':'model'},'source':'https://opencode.ai/docs/agents'},
 'openclaw-entries': {'format':'jsonc','fields':{'model':'model','effort':'thinkingDefault','temperature':'params.temperature','max_output_tokens':'params.maxTokens','cache_retention':'params.cacheRetention'},'source':'https://docs.openclaw.ai/gateway/config-agents/entries-and-multi-agent'},
 'openclaw-list': {'format':'jsonc','fields':{'model':'model','effort':'thinkingDefault','temperature':'params.temperature','max_output_tokens':'params.maxTokens','cache_retention':'params.cacheRetention'},'source':'https://docs.openclaw.ai/gateway/config-agents/entries-and-multi-agent'},
}
# Roo: только обнаружение; Continue и Cline — ограниченные профили ниже.
TOKEN = re.compile(r'\s+|//[^\r\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\\x00-\x1f])*"|[{}\[\]:,]|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?|true|false|null')

class JSONC:
    'Строгий JSON с комментариями и завершающими запятыми; прочий синтаксис JSON5 отклоняется. Отслеживание позиций значений.'
    def __init__(self,text):
        self.text=text; self.tokens=[]; pos=0; self.spans={}; self.objects={}
        while pos<len(text):
            m=TOKEN.match(text,pos); o.check(m is not None,'Неподдерживаемый синтаксис JSONC/JSON5')
            s=m.group(); start=pos; pos=m.end()
            if s.isspace() or s.startswith(('//','/*')): continue
            self.tokens.append((s,start,pos))
        self.i=0; self.value=self.parse((),0); o.check(self.i==len(self.tokens),'Лишние данные после JSONC')
    def peek(self): return self.tokens[self.i][0] if self.i<len(self.tokens) else None
    def take(self,expected=None):
        o.check(self.i<len(self.tokens),'Неожиданный конец JSONC'); t=self.tokens[self.i]; self.i+=1
        o.check(expected is None or t[0]==expected,'Неожиданный токен JSONC'); return t
    def parse(self,path,depth):
        o.check(depth<100,'Превышен предел вложенности JSONC'); t,start,end=self.take()
        if t=='{':
            v={}; trailing=False
            while self.peek()!='}':
                k,_,_=self.take(); o.check(k.startswith('"'),'Ожидается ключ объекта JSON'); k=json.loads(k)
                o.check(k not in v,'Повторяющийся ключ JSON'); self.take(':'); v[k]=self.parse(path+(k,),depth+1)
                if self.peek()!=',': trailing=False; break
                self.take(','); trailing=True
            _,close,end=self.take('}'); self.objects[path]=(close,bool(v),trailing)
        elif t=='[':
            v=[]
            while self.peek()!=']':
                v.append(self.parse(path+(len(v),),depth+1))
                if self.peek()!=',': break
                self.take(',')
            _,_,end=self.take(']')
        else: v=o.parse(t)
        self.spans[path]=(start,end); return v
    def edit(self,path,value):
        s=json.dumps(value,ensure_ascii=False,allow_nan=False)
        if path in self.spans:
            a,b=self.spans[path]; return self.text[:a]+s+self.text[b:]
        parent=path[:-1]; o.check(parent in self.objects,'Отсутствует родительский объект')
        close,has,trailing=self.objects[parent]; prefix=',' if has and not trailing else ''
        return self.text[:close]+prefix+' '+json.dumps(path[-1],ensure_ascii=False)+': '+s+' '+self.text[close:]

def yaml_parse(text):
    try: import yaml
    except ImportError: raise ValueError('Для YAML/frontmatter требуется PyYAML; устанавливайте только с разрешения пользователя')
    class Loader(yaml.SafeLoader): pass
    def mapping(loader,node):
        result={}
        for k,v in node.value:
            key=loader.construct_object(k,deep=True); o.check(isinstance(key,str) and key not in result,'Повторяющийся или нестроковый ключ YAML'); result[key]=loader.construct_object(v,deep=True)
        return result
    Loader.add_constructor('tag:yaml.org,2002:map',mapping)
    # Отклоняем алиасы и якоря (включая слияния): они могут скрывать общие изменения.
    try:
        o.check(not any(isinstance(t,(yaml.tokens.AnchorToken,yaml.tokens.AliasToken)) for t in yaml.scan(text)),'Алиасы и якоря YAML не поддерживаются')
        data=yaml.load(text,Loader=Loader)
    except yaml.YAMLError: raise ValueError('Неподдерживаемый или некорректный YAML') from None
    return data

def edit_yaml_scalar(text,path,value):
    """Замена только существующего скаляра по позиции узла, без сериализации всего YAML."""
    import yaml
    old=yaml_parse(text); node=yaml.compose(text,Loader=yaml.SafeLoader)
    for key in path:
        if isinstance(node,yaml.nodes.MappingNode):
            hits=[v for k,v in node.value if isinstance(k,yaml.nodes.ScalarNode) and k.value==key]
            o.check(len(hits)==1,'В YAML допускается только замена существующего поля'); node=hits[0]
        elif isinstance(node,yaml.nodes.SequenceNode) and type(key) is int:
            o.check(0<=key<len(node.value),'Индекс YAML вне диапазона'); node=node.value[key]
        else: raise ValueError('Неподдерживаемый путь YAML')
    o.check(isinstance(node,yaml.nodes.ScalarNode) and node.style not in ('|','>') and node.start_mark.line==node.end_mark.line,'Сложный или многострочный скаляр YAML не поддерживается')
    start,end=node.start_mark.index,node.end_mark.index
    # JSON-скаляры совместимы с YAML; полная семантическая проверка ниже.
    out=text[:start]+json.dumps(value,ensure_ascii=False,allow_nan=False)+text[end:]
    expected=copy.deepcopy(old); get(expected,path[:-1])[path[-1]]=value
    o.check(yaml_parse(out)==expected,'Правка изменила посторонние значения YAML'); return out

def frontmatter(text):
    m=re.match(r'\A---[ \t]*\r?\n(.*?)^---[ \t]*\r?\n?',text,re.M|re.S)
    o.check(m is not None,'Отсутствует блок frontmatter'); return m, yaml_parse(m.group(1))

def load(text,fmt):
    if fmt=='jsonc': return JSONC(text).value
    if fmt=='toml': return tomllib.loads(text)
    if fmt=='frontmatter': return frontmatter(text)[1]
    if fmt=='yaml': return yaml_parse(text)
    raise ValueError('Формат не поддерживается')

def get(data,path):
    for key in path: data=data[key]
    return data

def edit_flat(text,fmt,key,value):
    # Меняем только простые скалярные строки верхнего уровня; сложный синтаксис отклоняется.
    old=load(text,fmt); o.check(isinstance(old,dict),'Ожидается словарь')
    line_end='\r\n' if '\r\n' in text else '\n'; val=json.dumps(value,ensure_ascii=False,allow_nan=False)
    if fmt=='frontmatter':
        m,_=frontmatter(text); a,b=m.span(1); part=text[a:b]; sep=':'
    else:
        a,b=0,len(text); part=text; sep='='
    pat=re.compile(r'^'+re.escape(key)+r'[ \t]*'+sep+r'[ \t]*("(?:\\.|[^"\\])*"|\'(?:[^\'\r\n])*\'|[A-Za-z0-9_./#:@+-]+)([ \t]*(?:#[^\r\n]*)?)(?=\r?$)',re.M)
    hits=list(pat.finditer(part)); o.check(len(hits)<=1,'Неоднозначное скалярное значение')
    if key in old:
        o.check(len(hits)==1 and isinstance(old[key],str),'Синтаксис существующего скалярного значения не поддерживается')
        hit=hits[0]; part=part[:hit.start(1)]+val+part[hit.end(1):]
    else:
        # Вставляем в начало, не внутрь таблицы TOML или многострочной строки.
        part=key+(' = ' if sep=='=' else ': ')+val+line_end+part
    out=text[:a]+part+text[b:]; expect=copy.deepcopy(old); expect[key]=value
    o.check(load(out,fmt)==expect,'Правка затронула бы посторонние значения'); return out

def safe_text(root,rel):
    p=o.under(root,rel); o.check(p.is_file() and p.stat().st_nlink==1 and p.stat().st_size<=2_000_000,'Ожидается существующий файл допустимого размера'); return p,p.read_bytes().decode('utf-8')

def profile_path(profile,rel):
    p=Path(rel); parts=p.parts
    if profile.startswith('continue-'):
        names=('config.yaml','config.yml') if profile=='continue-yaml' else ('config.json',)
        return p.name in names and parts in ((p.name,),('.continue',p.name))
    if profile.startswith('cline-'):
        if profile=='cline-sdk': return p.suffix in ('.yaml','.yml') and (parts[:2]==('.cline','agents') or parts[:1]==('agents',))
        return p.suffix=='.md' and (parts[:2]==('.cline','agents') or parts[:1]==('agents',) or parts[:4]==('.cline','data','settings','agents') or parts[:3]==('data','settings','agents'))
    if profile=='gigacode-cli': return p.suffix=='.md' and (parts[:2]==('.gigacode','agents') or parts[:1]==('agents',))
    if profile=='claude-code': return p.suffix=='.md' and (parts[:2]==('.claude','agents') or parts[:1]==('agents',))
    if profile=='cursor-grok': return p.suffix=='.md' and parts[:2] in (('.cursor','agents'),('.grok','agents'))
    if profile=='codex': return p.suffix=='.toml' and (parts[:2]==('.codex','agents') or parts[:1]==('agents',))
    if profile.startswith('opencode-'): return p.name in ('opencode.json','opencode.jsonc') or (p.suffix=='.md' and parts[:2] in (('.opencode','agents'),('.opencode','agent')))
    if profile.startswith('openclaw-'): return p.name=='openclaw.json'
    return False

def scope_check(root,profile,rel):
    p=Path(rel)
    if profile=='gigacode-cli' and p.parts[:1]==('agents',): o.check(root.name=='.gigacode','Путь agents без префикса требует согласованного корня .gigacode')
    if profile.startswith('continue-') and len(p.parts)==1: o.check(root.name=='.continue','Требуется согласованный корень .continue')
    if profile.startswith('cline-') and p.parts[0] in ('agents','data'): o.check(root.name=='.cline','Требуется согласованный корень .cline')

def continue_rows(data,profile):
    o.check(isinstance(data,dict),'Ожидается словарь Continue')
    if profile=='continue-yaml': o.check(data.get('schema')=='v1','Требуется явно указанная схема Continue v1')
    rows=data.get('models',[]); o.check(isinstance(rows,list),'Ожидается список models')
    key='name' if profile=='continue-yaml' else 'title'
    for i,row in enumerate(rows):
        if not isinstance(row,dict): continue
        name=row.get(key)
        if isinstance(name,str) and name: yield (name,row,('models',i))

def continue_writable(entry):
    return 'uses' not in entry and 'override' not in entry and 'with' not in entry and all(isinstance(entry.get(k),str) and entry[k] and entry[k]!='AUTODETECT' and '${' not in entry[k] for k in ('model','provider'))

def cline_agent(entry):
    o.check(all(isinstance(entry.get(k),str) and entry[k].strip() for k in ('name','description')),'Профиль Cline требует name и description')

def file_format(profile,rel):
    if profile.startswith('opencode-') and Path(rel).suffix=='.md': return 'frontmatter'
    return PROFILES[profile]['format']

def locate(data,profile,agent,fmt,rel):
    if profile.startswith('continue-'):
        hits=[(row,path) for name,row,path in continue_rows(data,profile) if name==agent]
        o.check(len(hits)==1 and continue_writable(hits[0][0]),'Неоднозначная или неподдерживаемая запись модели Continue'); return hits[0][1]
    if profile.startswith('cline-'): cline_agent(data)
    if fmt in ('frontmatter','toml'):
        name=data.get('name')
        if not name and profile=='cursor-grok': name=Path(rel).stem
        if not name and profile.startswith('opencode-'):
            p=Path(rel); name='/'.join(p.with_suffix('').parts[2:])
        o.check(name==agent,'Несовпадение идентификатора агента'); return ()
    if profile.startswith('opencode-'):
        key='agents' if profile.endswith('v2') else 'agent'; o.check(isinstance(data.get(key),dict) and agent in data[key],'Агент отсутствует в выбранной схеме'); return (key,agent)
    if profile=='openclaw-entries':
        o.check(isinstance(data['agents'].get('entries'),dict) and agent in data['agents']['entries'],'Агент отсутствует'); return ('agents','entries',agent)
    if profile=='openclaw-list':
        rows=data['agents']['list']; ids=[i for i,r in enumerate(rows) if r.get('id')==agent]; o.check(len(ids)==1,'Неизвестный или повторяющийся ID агента'); return ('agents','list',ids[0])
    raise ValueError('Профиль не поддерживается')

def settings(profile,entry):
    result={}
    for k,path in PROFILES[profile]['fields'].items():
        try: result[k]=get(entry,tuple(path.split('.')))
        except (KeyError,TypeError): pass
    if profile.startswith('continue-'):
        for k in ('provider','roles','uses'):
            if k in entry: result[k]=entry[k]
    return result

def scan(a):
    root=o.safe_root(a.root); hits=o.discover(SimpleNamespace(root=a.root)); out=[]; warnings=[]; seen=set()
    for h in hits['candidates']:
        rel=h['path']; client=h['client_hint']; pair=(client,rel)
        if pair in seen or h['type']=='directory': continue
        seen.add(pair)
        # Не открываем хранилища настроек/секретов; только известные определения агентов и манифесты.
        candidates=[p for p in PROFILES if (p=={'GigaCode CLI':'gigacode-cli','Claude Code':'claude-code','Codex':'codex','Cursor':'cursor-grok','Grok Build':'cursor-grok'}.get(client) or (client=='OpenCode' and p.startswith('opencode-')) or (client=='OpenClaw' and p.startswith('openclaw-')) or (client=='Continue' and p.startswith('continue-')) or (client=='Cline' and p.startswith('cline-'))) and profile_path(p,rel)]
        # Старые YAML без явной схемы обрабатываем только существующим режимом чтения.
        if candidates==['continue-yaml']:
            try:
                _,text=safe_text(root,rel); data=load(text,'yaml')
                if not isinstance(data,dict) or data.get('schema')!='v1': candidates=[]
            except (ValueError,TypeError,KeyError,OSError,RecursionError): candidates=[]
        if not candidates:
            # Обнаружение ролей без записи; не выводим промпты или учётные данные.
            if client not in ('Roo Code','Continue'): continue
            if client=='Roo Code' and Path(rel).name not in ('.roomodes','custom_modes.yaml','custom_modes.json'): continue
            if client=='Continue' and Path(rel).name not in ('config.yaml','config.yml','config.json'): continue
            try:
                _,text=safe_text(root,rel); o.check(not o.TOKEN.search(text),'Содержимое с признаками секрета пропущено')
                data=load(text,'jsonc' if text.lstrip().startswith('{') else 'yaml'); o.check(isinstance(data,dict),'Ожидается словарь')
                if client=='Roo Code':
                    for row in data.get('customModes',[]):
                        item={'client':client,'agent':row['slug'],'path':rel,'declared_settings':{},'effective_verified':False,'write_supported':False,'note':'Привязку модели к API-профилю необходимо проверить штатными средствами клиента'}; o.clean(item); out.append(item)
                else:
                    for i,row in enumerate(data.get('models',[])):
                        if not isinstance(row,dict): continue
                        item={'client':client,'agent':row.get('name') or row.get('uses') or f'model-entry-{i}','path':rel,'declared_settings':{k:row[k] for k in ('model','provider','roles','uses') if k in row},'effective_verified':False,'write_supported':False,'note':'Запись модели может быть общей для нескольких ролей; это не индивидуальное переопределение агента'}; o.clean(item); out.append(item)
            except (ValueError,TypeError,KeyError,AttributeError,OSError,RecursionError): warnings.append({'path':rel,'reason':'Не удалось безопасно разобрать; проверьте штатными средствами клиента'})
            continue
        try:
            _,text=safe_text(root,rel)
            if o.TOKEN.search(text): warnings.append({'path':rel,'reason':'Содержимое с признаками секрета пропущено'}); continue
            for candidate in candidates: scope_check(root,candidate,rel)
            fmt=file_format(candidates[0],rel); data=load(text,fmt); o.check(isinstance(data,dict),'Ожидается словарь')
            if fmt in ('toml','frontmatter'):
                profile=candidates[0] if len(candidates)==1 else 'opencode-v2' # неоднозначно; не считается подтверждением
                if profile.startswith('cline-'): cline_agent(data)
                if profile=='gigacode-cli':
                    o.check(isinstance(data.get('name'),str) and bool(data['name'].strip()) and isinstance(data.get('description'),str) and bool(data['description'].strip()),'Для агента GigaCode обязательны name и description')
                name=data.get('name') or (Path(rel).stem if profile=='cursor-grok' else '/'.join(Path(rel).with_suffix('').parts[2:])); rows=[(name,data,profile)]
            else:
                rows=[]
                for profile in candidates:
                    if profile.startswith('continue-'):
                        rows.extend((name,row,profile) for name,row,_ in continue_rows(data,profile))
                        # Импортированные Hub-блоки только инвентаризируются, не раскрываются и не редактируются.
                        if profile=='continue-yaml':
                            rows.extend((row['uses'],row,profile) for row in data.get('models',[]) if isinstance(row,dict) and isinstance(row.get('uses'),str) and not row.get('name'))
                    elif profile.startswith('opencode-'):
                        table=data.get('agents' if profile.endswith('v2') else 'agent',{}); o.check(isinstance(table,dict),'Недопустимая таблица агентов'); rows.extend((k,v,profile) for k,v in table.items())
                    elif profile=='openclaw-entries': rows.extend((k,v,profile) for k,v in data.get('agents',{}).get('entries',{}).items())
                    else: rows.extend((v.get('id'),v,profile) for v in data.get('agents',{}).get('list',[]))
            for name,entry,profile in rows:
                if not isinstance(name,str) or not name or not isinstance(entry,dict): continue
                item={'client':client,'profile_hint':profile,'agent':name,'path':rel,'sha256':o.sha(text.encode()),'declared_settings':settings(profile,entry),'effective_verified':False,'write_supported':True}
                if profile.startswith('continue-'):
                    item['target_kind']='shared_model_entry'
                    item['write_supported']=continue_writable(entry) and sum(1 for n,_,_ in continue_rows(data,profile) if n==name)==1
                    item['note']='Общая запись модели, не субагент. Подтвердите все затронутые роли и текущий провайдер.'
                if profile.startswith('cline-'):
                    item['note']='Профиль SDK или agents-squad; подтвердите загрузчик, приоритеты, наследование и итоговую пару провайдер/модель.'
                if profile=='gigacode-cli':
                    item['model_selection']=entry.get('model','inherit')
                    item['note']='При отсутствии модели она наследуется от основной сессии; fast использует fastModel или переходит к inherit. Проверьте фактическую модель и провайдера в клиенте.'
                o.clean(item); json.dumps(item,allow_nan=False); out.append(item)
        except (ValueError,TypeError,KeyError,AttributeError,OSError,RecursionError): warnings.append({'path':rel,'reason':'Не удалось безопасно разобрать; проверьте штатными средствами клиента'})
    # Общие пути — признаки, не доказательство установленного клиента или приоритета.
    return {'root':str(root),'agents':out,'path_candidates':hits['candidates'],'warnings':warnings,'truncated':hits['truncated'],'effective_verified':False}

def validate_value(profile,field,value):
    if field in ('temperature','top_p'):
        o.check(type(value) in (int,float) and 0<=value<=(1 if field=='top_p' else 2),'Недопустимое значение параметра генерации')
    elif field=='reasoning': o.check(type(value) is bool,'Ожидается логическое значение reasoning')
    elif field in ('max_output_tokens','context_length','thinking_budget'): o.check(type(value) is int and value>0,'Ожидается положительное целое число')
    else:
        o.check(isinstance(value,str) and 0<len(value)<=200 and not any(c in value for c in '\r\n\x00'),'Недопустимый строковый параметр')
    if field=='temperature' and profile=='continue-yaml': o.check(value<=1,'В схеме Continue YAML температура не выше 1')
    if field=='model' and profile.startswith(('opencode-','openclaw-')): o.check('/' in value,'Ожидается ID в формате provider/model')

def change_agent(text,profile,fmt,rel,selection):
    # Доказательство — явное утверждение принимающего ИИ, не автоматическая проверка доступа.
    ev=selection['compatibility']; o.check(ev.get('client_version') and ev.get('checked_at') and ev.get('model_access_confirmed') is True and ev.get('precedence_checked') is True and ev.get('source_url','').startswith('https://'),'Нет доказательств совместимости или проверки приоритетов'); o.timestamp(ev['checked_at'])
    original=load(text,fmt);
    if profile=='gigacode-cli':
        o.check(isinstance(original.get('name'),str) and bool(original['name'].strip()) and isinstance(original.get('description'),str) and bool(original['description'].strip()),'Для агента GigaCode обязательны name и description')
    loc=locate(original,profile,selection['agent'],fmt,rel); entry=get(original,loc); changes=selection['settings']; o.check(isinstance(changes,dict) and changes,'Настройки не указаны')
    permitted=ev['allowed_values']; o.check(isinstance(permitted,dict),'Ожидаются точные поддерживаемые значения')
    current=settings(profile,entry); selected=changes.get('model',current.get('model')); o.check(isinstance(selected,str) and selected==ev.get('model'),'Доказательства должны соответствовать явно выбранной модели')
    if profile=='gigacode-cli' and selected in ('inherit','fast'):
        o.check(isinstance(ev.get('resolved_model'),str) and bool(ev['resolved_model'].strip()) and ev['resolved_model'] not in ('inherit','fast'),'Подтвердите фактическую модель для этого алиаса GigaCode')
    if profile.startswith('continue-'):
        o.check(ev.get('shared_roles_checked') is True and ev.get('provider')==entry.get('provider'),'Подтвердите все затронутые роли и неизменный провайдер Continue')
        o.check(selected!='AUTODETECT' and '${' not in selected,'Требуется конкретная модель Continue')
    if profile.startswith('cline-'):
        provider=changes.get('provider',current.get('provider',ev.get('resolved_provider')))
        o.check(isinstance(provider,str) and bool(provider.strip()) and provider==ev.get('provider'),'Требуется подтверждённая итоговая пара провайдер/модель Cline')
    # Смена модели с наследуемым или явным effort требует проверки итоговой комбинации.
    o.check(ev.get('final_tuple_checked') is True,'Итоговая комбинация параметров не проверена')
    expected=copy.deepcopy(original); before=text
    for field,value in changes.items():
        o.check(field in PROFILES[profile]['fields'],'Поле не поддерживается адаптером'); validate_value(profile,field,value)
        o.check(isinstance(permitted.get(field),list) and any(type(x)==type(value) and x==value for x in permitted[field]),'Значение отсутствует среди подтверждённых возможностей')
        path=loc+tuple(PROFILES[profile]['fields'][field].split('.'))
        # Не заменяем объектные model/fallback: их обрабатывает штатный клиент.
        try: existing=get(expected,path); o.check(not isinstance(existing,(dict,list)),'Структурированная настройка требует штатного редактирования')
        except KeyError: pass
        if fmt in ('toml','frontmatter'):
            o.check(len(path)==1,'Вложенный параметр frontmatter не поддерживается'); text=edit_flat(text,fmt,path[0],value); expected[path[0]]=value
        elif fmt=='yaml':
            text=edit_yaml_scalar(text,path,value); get(expected,path[:-1])[path[-1]]=value
        else:
            try: parent=get(expected,path[:-1])
            except KeyError:
                o.check((profile.startswith('openclaw-') and path[-2]=='params') or (profile=='continue-json' and path[-2]=='completionOptions'),'Отсутствует родительский объект'); parent=get(expected,path[:-2]); parent[path[-2]]={}; text=JSONC(text).edit(path[:-1],{}); parent=parent[path[-2]]
            o.check(isinstance(parent,dict),'Ожидается объект'); text=JSONC(text).edit(path,value); parent[path[-1]]=value
    o.check(load(text,fmt)==expected,'Неожиданное изменение смысла конфигурации');  o.clean(expected)
    return text,{'agent':selection['agent'],'before_settings':current,'after_settings':settings(profile,get(expected,loc)),'compatibility':ev}

def prepare(a):
    root=o.safe_root(a.root); state=o.state_root(a.state,True); req=o.clean(o.read(a.input)); profile=req['profile']; o.check(profile in PROFILES,'Профиль не поддерживается'); rel=req['path']; o.check(profile_path(profile,rel),'Путь не разрешён адаптером')
    scope_check(root,profile,rel)
    p,text=safe_text(root,rel); mode=o.writable_mode(p); o.check(not p.resolve().is_relative_to(state),'Нельзя менять файлы состояния'); o.check(o.sha(text.encode())==req['expected_sha256'],'Хеш исходного файла изменился'); o.check(req.get('backup_consent') is True,'Требуется явное согласие на локальное резервное копирование'); o.check(len(text.encode())<=500_000,'Файл слишком велик для безопасного резервирования')
    fmt=file_format(profile,rel); original=load(text,fmt); o.clean(original); o.check(not o.TOKEN.search(text),'Файл с признаками секретного содержимого отклонён')
    before=text; selections=req.get('selections')
    if selections is None: selections=[{k:req[k] for k in ('agent','settings','compatibility')}]
    o.check(isinstance(selections,list) and 0<len(selections)<=100,'Ожидается непустой список выборов допустимого размера')
    if fmt in ('frontmatter','toml'): o.check(len(selections)==1,'Определение одного агента не допускает несколько выборов')
    seen=set(); briefs=[]
    for selection in selections:
        agent=selection['agent']; o.check(agent not in seen,'Повторный выбор одного агента'); seen.add(agent)
        text,brief=change_agent(text,profile,fmt,rel,selection); briefs.append(brief)
    o.check(text!=before,'Фактических изменений нет'); o.clean(load(text,fmt))
    if fmt=='frontmatter': o.check(before[frontmatter(before)[0].end():]==text[frontmatter(text)[0].end():],'Изменились инструкции агента')
    plan={'schema_version':2,'mode':mode,'root':str(root),'path':rel,'agent':briefs[0]['agent'] if len(briefs)==1 else '(multiple)','profile':profile,'format':fmt,'before_text':before,'after_text':text,'before_sha256':o.sha(before.encode()),'after_sha256':o.sha(text.encode()),'briefs':briefs}
    pid=o.sha(o.encoded(plan)); directory=o.under(state,'adapter-transactions'); directory.mkdir(mode=0o700,exist_ok=True); dst=o.under(directory,pid+'.json'); o.check(not dst.exists(),'План уже существует'); o.check(len(o.encoded(plan))<=5_000_000,'Размер плана превышает предел хранения'); o.atomic(dst,o.encoded(plan))
    return preview(plan,pid,'prepared')

def preview(plan,pid,status,rollback=False):
    changes=[]
    for brief in plan['briefs']:
        a,b=brief['before_settings'],brief['after_settings']; a,b=(b,a) if rollback else (a,b)
        changes.append({'agent':brief['agent'],'diff':o.diff(a,b)})
    return {'id':pid,'path':plan['path'],'agent':plan['agent'],'profile':plan['profile'],'status':status,'diff':changes,'before_sha256':plan['after_sha256' if rollback else 'before_sha256'],'after_sha256':plan['before_sha256' if rollback else 'after_sha256'],'runtime_verified':False}

def transaction(a):
    root=o.safe_root(a.root); state=o.state_root(a.state)
    with o.project_lock(root):
        o.no_pending_group(root,state)
        o.no_committed_component(root,state,'adapter',a.id)
        return _transaction(a)

def _transaction(a):
    root=o.safe_root(a.root); state=o.state_root(a.state); pid=o.ident(a.id); plan=o.read(o.under(state,'adapter-transactions/'+pid+'.json')); o.check(o.sha(o.encoded(plan))==pid and plan['root']==str(root),'Нарушена целостность плана или не совпадает проект'); o.check(profile_path(plan['profile'],plan['path']),'Недопустимая цель плана'); scope_check(root,plan['profile'],plan['path']); p,text=safe_text(root,plan['path']); o.check(not p.resolve().is_relative_to(state),'Нельзя менять файлы состояния'); mode=o.writable_mode(p); o.check('mode' not in plan or plan['mode']==mode,'Права файла изменились; обновите план'); rollback=a.cmd in ('rollback','rollback-preview'); old='after' if rollback else 'before'; new='before' if rollback else 'after'; o.check(o.sha(text.encode())==plan[old+'_sha256'],'Конфигурация изменилась; перезапись запрещена'); replacement=plan[new+'_text']; o.check(o.sha(replacement.encode())==plan[new+'_sha256'],'План повреждён'); o.clean(load(replacement,plan['format'])); o.check(not o.TOKEN.search(replacement),'Содержимое с признаками секрета отклонено')
    if a.cmd in ('preview','rollback-preview'): return preview(plan,pid,'preview',rollback)
    o.check(a.approve==pid,'Требуется точный ID согласованного плана'); o.check(o.sha(p.read_bytes())==plan[old+'_sha256'] and o.writable_mode(p)==mode,'Конфигурация или права изменились'); o.atomic(p,replacement.encode(),mode); o.check(o.sha(p.read_bytes())==plan[new+'_sha256'],'Хеш после записи не совпадает'); return preview(plan,pid,'restored' if rollback else 'saved',rollback)

def history(a):
    root=o.safe_root(a.root); state=o.state_root(a.state); d=o.under(state,'adapter-transactions'); rows=[]
    for file in sorted(d.glob('*.json')) if d.is_dir() else []:
        plan=o.read(file); o.check(o.sha(o.encoded(plan))==file.stem,'Нарушена целостность плана')
        if plan['root']!=str(root): continue
        try: _,text=safe_text(root,plan['path']); h=o.sha(text.encode()); status='matches_after' if h==plan['after_sha256'] else 'matches_before' if h==plan['before_sha256'] else 'diverged'
        except (ValueError,OSError): status='missing_or_unreadable'
        rows.append({'id':file.stem,'path':plan['path'],'agent':plan['agent'],'state':status})
    return rows

def main():
    o.localize_cli(); p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True,title='Команды')
    specs={'profiles':(), 'scan':('root',),'prepare':('root','state','input'),'history':('root','state'),'preview':('root','state','id'),'apply':('root','state','id','approve'),'rollback-preview':('root','state','id'),'rollback':('root','state','id','approve')}
    for cmd,fields in specs.items():
        s=sub.add_parser(cmd,help=o.COMMAND_HELP[cmd],description=o.COMMAND_HELP[cmd])
        for f in fields: s.add_argument('--'+f,required=True,help=o.ARG_HELP[f])
    a=p.parse_args(); funcs={'profiles':lambda _:PROFILES,'scan':scan,'prepare':prepare,'history':history}
    try: print(json.dumps(funcs.get(a.cmd,transaction)(a),ensure_ascii=False,indent=2,allow_nan=False))
    except (ValueError,TypeError,KeyError,OSError,AttributeError,RecursionError) as e:
        # Ошибки разбора могут содержать частный текст: выводим только свои фиксированные сообщения.
        print(json.dumps({'error':str(e) if type(e) is ValueError else type(e).__name__},ensure_ascii=False)); return 1
    return 0

if __name__=='__main__': sys.exit(main())
