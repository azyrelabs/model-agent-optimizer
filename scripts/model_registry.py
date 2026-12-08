#!/usr/bin/env python3
"""Реестр моделей: разрешённые GET-каталоги, локальные импорты и подтверждение доступа."""
import argparse
import json
from http.client import HTTPException
import math
import os
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import (Request, build_opener, HTTPRedirectHandler,
                            ProxyHandler, HTTPSHandler)
import optimizer as o

# Фиксированные адреса: входные данные каталога не управляют сетевыми запросами.
# endpoint, переменная окружения, формат, документация
PROVIDERS = {
    'openai': ('https://api.openai.com/v1/models', 'OPENAI_API_KEY', 'data', 'https://developers.openai.com/api/reference/resources/models/methods/list'),
    'anthropic': ('https://api.anthropic.com/v1/models', 'ANTHROPIC_API_KEY', 'anthropic', 'https://platform.claude.com/docs/en/api/models/list'),
    'gemini': ('https://generativelanguage.googleapis.com/v1beta/models', 'GEMINI_API_KEY', 'gemini', 'https://ai.google.dev/api/models'),
    'deepseek': ('https://api.deepseek.com/models', 'DEEPSEEK_API_KEY', 'data', 'https://api-docs.deepseek.com/api/list-models/'),
    'mistral': ('https://api.mistral.ai/v1/models', 'MISTRAL_API_KEY', 'data', 'https://docs.mistral.ai/api/endpoint/models'),
    'gigachat': ('https://api.giga.chat/v1/models', 'GIGACHAT_ACCESS_TOKEN', 'data', 'https://developers.sber.ru/docs/ru/gigachat/api/reference/rest/get-models'),
    'openrouter': ('https://openrouter.ai/api/v1/models', None, 'openrouter', 'https://openrouter.ai/docs/api/api-reference/models/get-models'),
    'ollama': ('http://127.0.0.1:11434/api/tags', None, 'ollama', 'https://docs.ollama.com/api/tags'),
    'lmstudio': ('http://127.0.0.1:1234/v1/models', 'LM_API_TOKEN', 'data', 'https://lmstudio.ai/docs/developer/openai-compat/models'),
    'local-openai': ('http://127.0.0.1:8000/v1/models', None, 'data', 'https://lmstudio.ai/docs/developer/openai-compat/models'),
}
LOCAL = {'ollama', 'lmstudio', 'local-openai'}
MAX_BYTES = 5_000_000
MAX_MODELS = 5000
MAX_PAGES = 10
PARAMETERS = {'temperature','top_p','top_k','max_tokens','max_completion_tokens','max_output_tokens','reasoning','reasoning_effort','thinking','thinking_budget','tools','tool_choice','response_format','structured_outputs','seed','stop','frequency_penalty','presence_penalty','include_reasoning','verbosity','repetition_penalty','min_p','logit_bias','logprobs','top_logprobs'}
MODALITIES = {'text','image','audio','video','file','pdf','embedding'}
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_./:@+\-]{0,299}\Z')


def model_id(value):
    o.check(isinstance(value, str) and ID.fullmatch(value) and '..' not in value.split('/'), 'Некорректный ID модели')
    o.clean(value)
    return value


def short(value):
    if isinstance(value, str) and len(value) <= 200 and not any(ord(c)<32 or ord(c)==127 for c in value):
        try: return o.clean(value)
        except ValueError: pass
    return None


def positive(value):
    return value if type(value) is int and 0 < value <= 10**12 else None


def nonnegative(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)): return None
    if isinstance(value, str) and len(value)>40: return None
    try: result = float(value)
    except (ValueError, OverflowError): return None
    return result if math.isfinite(result) and 0 <= result <= 10**12 else None


def select_list(value, allowed):
    return sorted({x for x in value if isinstance(x,str) and x in allowed}) if isinstance(value,list) else None


def obj(value): return value if isinstance(value,dict) else {}


def normalize_item(item, fmt):
    o.check(isinstance(item,dict), 'Некорректная запись каталога')
    raw_id = item.get('name') if fmt=='gemini' else item.get('model',item.get('name')) if fmt=='ollama' else item.get('id')
    mid = model_id(raw_id)
    metadata = {}
    def put(k,v):
        if v is not None: metadata[k]=v
    if fmt=='gemini':
        put('input_limit',positive(item.get('inputTokenLimit')))
        put('output_limit',positive(item.get('outputTokenLimit')))
        put('revision',short(item.get('version')))
        put('generation_methods',select_list(item.get('supportedGenerationMethods'),{'generateContent','streamGenerateContent','embedContent','countTokens','generateMessage','generateText','bidiGenerateContent','predict','batchGenerateContent'}))
        put('temperature_default',nonnegative(item.get('temperature')))
        put('temperature_max',nonnegative(item.get('maxTemperature')))
        put('top_p_default',nonnegative(item.get('topP')))
        put('thinking_supported',item.get('thinking') if type(item.get('thinking')) is bool else None)
    elif fmt=='openrouter':
        put('context_window',positive(item.get('context_length')))
        put('output_limit',positive(obj(item.get('top_provider')).get('max_completion_tokens')))
        put('canonical_id',short(item.get('canonical_slug')))
        put('supported_parameters',select_list(item.get('supported_parameters'),PARAMETERS))
        for k in ('input_modalities','output_modalities'):
            put(k,select_list(obj(item.get('architecture')).get(k),MODALITIES))
        pricing=obj(item.get('pricing'))
        # OpenRouter объявляет цены за токен в USD, а не за миллион.
        prices={k:nonnegative(pricing.get(k)) for k in ('prompt','completion','input_cache_read','input_cache_write')}
        prices={k:v for k,v in prices.items() if v is not None}
        if prices: put('catalog_usd_per_token',prices)
    elif fmt=='ollama':
        details=obj(item.get('details'))
        for k in ('format','family','parameter_size','quantization_level'): put(k,short(details.get(k)))
        digest=item.get('digest')
        put('weights_digest',digest if isinstance(digest,str) and re.fullmatch(r'(?:sha256:)?[0-9a-f]{64}',digest) else None)
        put('weights_bytes',positive(item.get('size')))
    elif fmt=='anthropic':
        put('input_limit',positive(item.get('max_input_tokens')))
        put('output_limit',positive(item.get('max_tokens')))
        lifecycle=item.get('lifecycle')
        put('lifecycle',lifecycle if lifecycle in ('active','deprecated','retired') else None)
    return {'model_id':mid,'metadata':metadata,'access_status':'unknown','generation_verified':False,'client_compatibility':'unknown'}


def items(payload,fmt):
    o.check(isinstance(payload,dict),'Каталог должен быть JSON-объектом')
    key='models' if fmt in ('gemini','ollama') else 'data'
    data=payload.get(key)
    o.check(isinstance(data,list) and len(data)<=MAX_MODELS,'Неожиданный формат или размер каталога')
    return [normalize_item(x,fmt) for x in data]


def next_query(payload,fmt):
    if fmt=='gemini':
        token=payload.get('nextPageToken')
        if token:
            o.check(isinstance(token,str) and len(token)<=2048 and not any(ord(c)<32 for c in token),'Некорректный курсор каталога')
            return {'pageToken':token}
    elif fmt=='anthropic' and payload.get('has_more') is True:
        return {'after_id':model_id(payload.get('last_id'))}
    return None


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def get_json(url,headers):
    # Запрещены редиректы и автоматические прокси; TLS проверяется штатным доверенным хранилищем.
    opener=build_opener(ProxyHandler({}),NoRedirect(),HTTPSHandler(context=ssl.create_default_context()))
    req=Request(url,headers={'Accept':'application/json','User-Agent':'model-agent-optimizer',**headers},method='GET')
    try:
        with opener.open(req,timeout=10) as response:
            content=response.read(MAX_BYTES+1)
    except HTTPError as exc:
        raise ValueError(f'Каталог вернул HTTP {exc.code}; доступ к моделям не подтверждён') from None
    except (URLError,TimeoutError,OSError,HTTPException):
        raise ValueError('Не удалось получить каталог; доступ к моделям не подтверждён') from None
    o.check(len(content)<=MAX_BYTES,'Каталог превышает допустимый размер')
    try: return o.parse(content)
    except (ValueError,UnicodeError,RecursionError): raise ValueError('Некорректный JSON каталога') from None


def endpoint(provider,port=None):
    url=PROVIDERS[provider][0]
    if port is not None:
        o.check(provider in LOCAL and type(port) is int and 1<=port<=65535,'Порт допустим только для локального экземпляра')
        url=re.sub(r'127\.0\.0\.1:\d+',f'127.0.0.1:{port}',url)
    return url


def auth(provider):
    env=PROVIDERS[provider][1]
    if not env: return {}
    secret=os.environ.get(env)
    if not secret and provider=='lmstudio': return {}
    o.check(bool(secret),'Не настроена необходимая переменная окружения')
    o.check(len(secret)<=16384 and all(32<ord(c)<127 for c in secret),'Некорректный формат учётных данных')
    if provider=='anthropic': return {'x-api-key':secret,'anthropic-version':'2023-06-01'}
    if provider=='gemini': return {'x-goog-api-key':secret}
    return {'Authorization':'Bearer '+secret}


def snapshot(provider,route,rows,origin,complete,url=None,client=None):
    o.ident(route)
    o.check(len(rows)<=MAX_MODELS,'Слишком много моделей в каталоге')
    ids=[r['model_id'] for r in rows]
    o.check(len(set(ids))==len(ids),'Повторяющиеся ID моделей; требуется уточнение каталога')
    result={'schema_version':1,'route_id':route,'provider':provider,'checked_at':o.now().isoformat(),'origin':origin,'complete':complete,'models':sorted(rows,key=lambda x:x['model_id']),'quota_verified':False,'client':client}
    if provider in PROVIDERS: result['documentation']=PROVIDERS[provider][3]
    if url: result['endpoint']=url
    return o.clean(result)


def probe(provider,route,approve,port=None,fetch=get_json):
    o.ident(route)
    url=endpoint(provider,port)
    o.check(approve==url,'Необходимо отдельное согласие на точный адрес GET-каталога')
    headers=auth(provider)
    fmt=PROVIDERS[provider][2]
    rows=[]; query=None; seen=set(); complete=False
    for _ in range(MAX_PAGES):
        payload=fetch(url+('?' + urlencode(query) if query else ''),headers)
        rows.extend(items(payload,fmt))
        o.check(len(rows)<=MAX_MODELS,'Превышено ограничение количества моделей')
        query=next_query(payload,fmt)
        if not query: complete=True; break
        cursor=tuple(query.items()); o.check(cursor not in seen,'Каталог повторяет курсор'); seen.add(cursor)
    origin='public_catalog' if provider=='openrouter' else 'local_catalog' if provider in LOCAL else 'authenticated_catalog'
    return snapshot(provider,route,rows,origin,complete,url)


def import_catalog(provider,route,payload):
    fmt=PROVIDERS[provider][2]
    return snapshot(provider,route,items(payload,fmt),'imported_catalog',False)


def import_client(provider,route,payload):
    # Любое семейство/шлюз/подписка; никаких сетевых действий.
    o.ident(provider)
    o.check(isinstance(payload,dict),'Ожидается объект со списком моделей клиента')
    client=short(payload.get('client')); o.check(client is not None and client.strip(),'Укажите клиент и версию')
    models=payload.get('models'); o.check(isinstance(models,list) and len(models)<=MAX_MODELS,'Некорректный список моделей')
    rows=[{'model_id':model_id(m),'metadata':{},'access_status':'unknown','generation_verified':False,'client_compatibility':'unknown'} for m in models]
    return snapshot(provider,route,rows,'client_reported',False,client=client)


def providers(inspect_env=False):
    result=[]
    for key,(url,env,fmt,doc) in PROVIDERS.items():
        r={'provider':key,'endpoint':url,'documentation':doc,'environment_variable':env,'local':key in LOCAL}
        if inspect_env: r['environment_present']=bool(os.environ.get(env)) if env else None
        result.append(r)
    return result


def safe_metadata(value):
    m=obj(value); out={}
    for key in ('input_limit','output_limit','context_window','weights_bytes'):
        v=positive(m.get(key))
        if v is not None: out[key]=v
    for key in ('revision','canonical_id','format','family','parameter_size','quantization_level'):
        v=short(m.get(key))
        if v is not None: out[key]=v
    for key in ('temperature_default','temperature_max','top_p_default'):
        v=nonnegative(m.get(key))
        if v is not None: out[key]=v
    for key,allowed in (('supported_parameters',PARAMETERS),('input_modalities',MODALITIES),('output_modalities',MODALITIES),('generation_methods',{'generateContent','streamGenerateContent','embedContent','countTokens','generateMessage','generateText','bidiGenerateContent','predict','batchGenerateContent'})):
        v=select_list(m.get(key),allowed)
        if v is not None: out[key]=v
    if type(m.get('thinking_supported')) is bool: out['thinking_supported']=m['thinking_supported']
    if m.get('lifecycle') in ('active','deprecated','retired'): out['lifecycle']=m['lifecycle']
    digest=m.get('weights_digest')
    if isinstance(digest,str) and re.fullmatch(r'(?:sha256:)?[0-9a-f]{64}',digest): out['weights_digest']=digest
    prices={k:nonnegative(obj(m.get('catalog_usd_per_token')).get(k)) for k in ('prompt','completion','input_cache_read','input_cache_write')}
    prices={k:v for k,v in prices.items() if v is not None}
    if prices: out['catalog_usd_per_token']=prices
    return out

def registry(snapshots):
    o.check(isinstance(snapshots,list) and len(snapshots)<=100,'Ожидается список снимков (до 100)')
    seen=set(); out=[]
    for s in snapshots:
        o.check(isinstance(s,dict) and s.get('schema_version')==1,'Некорректная версия снимка')
        route=o.ident(s.get('route_id')); o.check(route not in seen,'Повторяющийся маршрут; выберите один актуальный снимок'); seen.add(route)
        o.ident(s.get('provider')); age=(o.now()-o.timestamp(s['checked_at'])).total_seconds()
        rows=s.get('models'); o.check(isinstance(rows,list) and len(rows)<=MAX_MODELS,'Некорректный снимок')
        ids=[model_id(r['model_id']) for r in rows]; o.check(len(ids)==len(set(ids)),'Повтор модели в снимке')
        # История не является подтверждением текущих прав; импортированные данные не получают доверия.
        o.clean(s)
        o.check(s.get('origin') in ('public_catalog','local_catalog','authenticated_catalog','imported_catalog','client_reported'), 'Неизвестный тип источника')
        copied={k:s[k] for k in ('schema_version','route_id','provider','checked_at','origin','complete') if k in s}
        if s['provider'] in PROVIDERS: copied['documentation']=PROVIDERS[s['provider']][3]
        if short(s.get('client')): copied['client']=short(s['client'])
        # Снимок мог быть подменён: происхождение и дата являются заявленными, не заверенными.
        copied['snapshot_authenticity_verified']=False
        if s['provider'] in PROVIDERS and s.get('endpoint'):
            candidate=s['endpoint']; expected=endpoint(s['provider'])
            if candidate==expected: copied['endpoint']=expected
            elif s['provider'] in LOCAL and isinstance(candidate,str):
                match=re.fullmatch(r'http://127\.0\.0\.1:(\d{1,5})(/api/tags|/v1/models)',candidate)
                if match and 1<=int(match[1])<=65535 and candidate==endpoint(s['provider'],int(match[1])): copied['endpoint']=candidate
        copied['models']=[{'model_id':r['model_id'],'metadata':safe_metadata(r.get('metadata'))} for r in rows]
        copied['freshness']='unknown_observation_date' if s['origin'] in ('imported_catalog','client_reported') else 'fresh' if 0<=age<86400 else 'stale_or_future'
        copied['quota_verified']=False
        for row in copied['models']:
            row['access_status']='unknown'; row['generation_verified']=False; row['client_compatibility']='unknown'; row.pop('access_evidence',None)
        out.append(copied)
    return {'schema_version':1,'checked_at':o.now().isoformat(),'routes':out,'requires_current_access_confirmation':True}


def main():
    o.localize_cli()
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True,title='Команды')
    q=sub.add_parser('providers',help='Список реализованных каталогов'); q.add_argument('--inspect-env',action='store_true',help='Проверить только наличие известных переменных')
    for name in ('probe','import-catalog','import-client'):
        q=sub.add_parser(name,help={'probe':'Получить согласованный GET-каталог','import-catalog':'Обработать локальный JSON каталога','import-client':'Импортировать список моделей произвольного клиента'}[name]); q.add_argument('--provider',required=True,choices=None if name=='import-client' else tuple(PROVIDERS),help='Поставщик доступа'); q.add_argument('--route',required=True,help='Несекретный уникальный ID маршрута')
        if name=='probe':
            q.add_argument('--approve',required=True,help='Точный согласованный URL каталога'); q.add_argument('--port',type=int,help='Порт согласованного локального экземпляра')
        else: q.add_argument('--input',required=True,help='Локальный входной JSON')
    q=sub.add_parser('registry',help='Объединить снимки без подтверждения текущих прав'); q.add_argument('--input',required=True,help='JSON-массив снимков')
    a=p.parse_args()
    try:
        if a.cmd=='providers': result=providers(a.inspect_env)
        elif a.cmd=='probe': result=probe(a.provider,a.route,a.approve,a.port)
        elif a.cmd=='import-catalog': result=import_catalog(a.provider,a.route,o.read(a.input))
        elif a.cmd=='import-client': result=import_client(a.provider,a.route,o.read(a.input))
        else: result=registry(o.read(a.input))
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False)); return 0
    except (ValueError,TypeError,KeyError,OSError,AttributeError,RecursionError) as exc:
        # Не возвращаем тела HTTP-ошибок, заголовки, входные данные и произвольные исключения.
        message=str(exc) if type(exc) is ValueError and not o.TOKEN.search(str(exc)) else 'Не удалось обработать каталог или входные данные'
        print(json.dumps({'error':message},ensure_ascii=False)); return 1

if __name__=='__main__': raise SystemExit(main())
