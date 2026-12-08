#!/usr/bin/env python3
"""Ручные сравнительные текстовые испытания: план, запуск, слепая оценка, отчёт."""
import argparse
import json
import math
import os
from pathlib import Path
import random
import secrets
import ssl
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPSHandler
import optimizer as o
import model_registry as registry

# Никаких произвольных URL, команд оболочки, инструментов моделей или редиректов.
ROUTES = {
    'openai': ('https://api.openai.com/v1/chat/completions','chat','OPENAI_API_KEY',False),
    'anthropic': ('https://api.anthropic.com/v1/messages','anthropic','ANTHROPIC_API_KEY',False),
    'openrouter': ('https://openrouter.ai/api/v1/chat/completions','chat','OPENROUTER_API_KEY',False),
    'ollama': ('http://127.0.0.1:11434/api/chat','ollama',None,True),
    'lmstudio': ('http://127.0.0.1:1234/v1/chat/completions','chat','LM_API_TOKEN',True),
    'local-openai': ('http://127.0.0.1:8000/v1/chat/completions','chat',None,True),
}
MAX_CALLS = 100
MAX_RESPONSE = 1_000_000
MAX_PLAN = 2_000_000


def require_keys(d, required, optional=()):
    o.check(isinstance(d,dict) and set(required)<=set(d)<=set(required)|set(optional),'Некорректная схема объекта')


def number(x, low, high):
    o.check(type(x) in (float,int) and math.isfinite(x) and low<=x<=high,'Число вне допустимого диапазона')
    return x


def integer(x,low,high):
    o.check(type(x) is int and low<=x<=high,'Целое число вне допустимого диапазона')
    return x


def text(x, maxlen=100000):
    o.check(isinstance(x,str) and 0<len(x.strip()) and len(x)<=maxlen,'Некорректная длина текста')
    return x


def labels(x):
    o.check(isinstance(x,list) and 1<=len(x)<=30,'Нужен список критериев')
    for v in x: text(v,300)
    o.check(len(set(x))==len(x),'Критерии должны быть уникальны')
    return x


def route_url(c):
    url,_,_,local=ROUTES[c['provider']]
    if 'port' in c:
        o.check(local,'Порт допустим только для локального сервера')
        import re
        url=re.sub(r'127\.0\.0\.1:\d+',f"127.0.0.1:{integer(c['port'],1,65535)}",url)
    return url


def settings(c):
    p=c['parameters']; _,fmt,_,_=ROUTES[c['provider']]
    limit=c['max_output_tokens']
    allowed={'temperature','top_p','reasoning_effort','thinking_budget','thinking','effort','seed'}
    require_keys(p,(),allowed)
    if 'temperature' in p: number(p['temperature'],0,2)
    if 'top_p' in p: number(p['top_p'],0,1)
    if 'seed' in p: integer(p['seed'],0,2**31-1)
    if fmt=='chat':
        o.check(set(p)<={'temperature','top_p','reasoning_effort','seed'},'Параметр не поддержан этим маршрутом')
        if 'reasoning_effort' in p: o.check(p['reasoning_effort'] in ('none','minimal','low','medium','high','xhigh','max'),'Недопустимый reasoning_effort')
        field='max_completion_tokens' if c['provider']=='openai' else 'max_tokens'
        return {field:limit,**p}
    if fmt=='ollama':
        o.check(set(p)<={'temperature','top_p','thinking','seed'},'Параметр не поддержан Ollama')
        opts={k:v for k,v in p.items() if k!='thinking'}; opts['num_predict']=limit
        out={'options':opts}
        if 'thinking' in p:
            o.check(type(p['thinking']) is bool or p['thinking'] in ('low','medium','high'),'Недопустимый режим think')
            out['think']=p['thinking']
        return out
    o.check(set(p)<={'temperature','top_p','thinking_budget','thinking','effort'},'Параметр не поддержан Anthropic')
    out={'max_tokens':limit,**{k:v for k,v in p.items() if k in ('temperature','top_p')}}
    if 'thinking_budget' in p:
        o.check('thinking' not in p and 'effort' not in p and not ({'temperature','top_p'} & set(p)),'Несовместимые настройки thinking')
        out['thinking']={'type':'enabled','budget_tokens':integer(p['thinking_budget'],1024,limit-1)}
    if 'thinking' in p:
        o.check(p['thinking'] in ('adaptive','disabled') and not ({'temperature','top_p'} & set(p)),'Некорректное сочетание thinking')
        out['thinking']={'type':p['thinking']}
    if 'effort' in p:
        o.check(p.get('thinking')=='adaptive' and p['effort'] in ('low','medium','high','xhigh','max'),'effort требует подтверждённого adaptive thinking')
        out['output_config']={'effort':p['effort']}
    return out


def validate(plan):
    o.clean(plan)
    require_keys(plan,('schema_version','baseline_id','candidates','cases','repetitions','estimated_budget_usd','retain_outputs'),('seed',))
    o.check(plan['schema_version']==1 and type(plan['schema_version']) is int,'Неизвестная версия плана')
    o.check(plan['retain_outputs'] is True,'Для слепой оценки нужно отдельное согласие на локальное хранение ответов')
    integer(plan['repetitions'],1,10)
    number(plan['estimated_budget_usd'],0,100000)
    if 'seed' in plan: integer(plan['seed'],0,2**31-1)
    cs,ts=plan['candidates'],plan['cases']
    o.check(isinstance(cs,list) and 2<=len(cs)<=12 and isinstance(ts,list) and 1<=len(ts)<=30,'Нужно 2–12 кандидатов и 1–30 заданий')
    ids=[]; tids=[]
    for c in cs:
        require_keys(c,('id','provider','route_id','model','max_output_tokens','parameters','compatibility_evidence','estimated_max_call_usd'),('port','price_usd_per_million'))
        ids.append(o.ident(c['id'])); o.ident(c['route_id']); registry.model_id(c['model'])
        o.check(c['provider'] in ROUTES,'Нет исполняемого маршрута; используйте штатный клиент отдельно')
        text(c['compatibility_evidence'],2000); integer(c['max_output_tokens'],1,1000000); route_url(c); settings(c)
        number(c['estimated_max_call_usd'],0,10000)
        if not ROUTES[c['provider']][3]: o.check(c['estimated_max_call_usd']>0,'Для облачного вызова нужна ненулевая оценка верхнего расхода')
        if 'price_usd_per_million' in c:
            require_keys(c['price_usd_per_million'],('input','output'))
            for v in c['price_usd_per_million'].values(): number(v,0,1000000)
    o.check(len(ids)==len(set(ids)) and plan['baseline_id'] in ids,'Дубли кандидатов или отсутствует текущая конфигурация')
    for t in ts:
        require_keys(t,('id','prompt','criteria','critical_checks'),('system','language','role','review'))
        tids.append(o.ident(t['id'])); text(t['prompt']); labels(t['criteria']); labels(t['critical_checks'])
        for k in ('system','language','role','review'):
            if k in t: text(t[k],50000 if k=='system' else 2000)
    o.check(len(tids)==len(set(tids)),'Дубли заданий')
    count=len(cs)*len(ts)*plan['repetitions']; cost=sum(c['estimated_max_call_usd'] for c in cs)*len(ts)*plan['repetitions']
    o.check(count<=MAX_CALLS,'Слишком много вызовов в одном плане')
    o.check(cost<=plan['estimated_budget_usd']+1e-9,'Оценка расходов превышает согласованный бюджет')
    o.check(len(o.encoded(plan))<=MAX_PLAN,'Слишком большой план')
    return {'approval_id':o.sha(o.encoded(plan)),'calls':count,'estimated_max_usd':round(cost,8),'budget_is_hard_limit':False,
            'baseline_id':plan['baseline_id'],'routes':[{'candidate_id':c['id'],'url':route_url(c),'model':c['model'],'parameters':settings(c),'estimated_max_call_usd':c['estimated_max_call_usd']} for c in cs],
            'tasks':[{'task_id':t['id'],'sha256':o.sha(o.encoded(t))} for t in ts],
            'warning':'Оценка, не финансовый лимит API. Проверьте цены, фактическое право доступа и внешний лимит аккаунта. Будут отправлены все промпты, ответы сохраняются локально.'}


def headers(c):
    _,fmt,env,local=ROUTES[c['provider']]
    if env is None: return {}
    value=os.environ.get(env)
    if not value and local: return {}
    o.check(bool(value) and len(value)<=16384 and all(32<ord(ch)<127 for ch in value),'Отсутствуют или некорректны учётные данные маршрута')
    if fmt=='anthropic': return {'x-api-key':value,'anthropic-version':'2023-06-01'}
    return {'Authorization':'Bearer '+value}


def payload(c,t):
    _,fmt,_,_=ROUTES[c['provider']]
    messages=[{'role':'user','content':t['prompt']}]
    out={'model':c['model'],**settings(c)}
    if t.get('system'):
        if fmt=='anthropic': out['system']=t['system']
        else: messages.insert(0,{'role':'system','content':t['system']})
    out['messages']=messages
    if fmt!='anthropic': out['stream']=False
    if c['provider']=='openai': out['store']=False
    return out


def post(url, auth, body):
    opener=build_opener(ProxyHandler({}),registry.NoRedirect(),HTTPSHandler(context=ssl.create_default_context()))
    req=Request(url,data=o.encoded(body),headers={'Content-Type':'application/json','Accept':'application/json',**auth},method='POST')
    try:
        with opener.open(req,timeout=600) as response: raw=response.read(MAX_RESPONSE+1)
    except HTTPError as exc: raise ValueError(f'HTTP {exc.code}; вызов мог быть оплачен') from None
    except (URLError,TimeoutError,OSError,HTTPException): raise ValueError('Сетевой сбой; факт списания неизвестен') from None
    o.check(len(raw)<=MAX_RESPONSE,'Ответ превысил технический лимит')
    return o.parse(raw)


def count(v): return v if type(v) is int and 0<=v<=10**12 else None


def normalize(c,r):
    _,fmt,_,_=ROUTES[c['provider']]
    u=r.get('usage',{}) or {}; cost=None
    if fmt=='chat':
        ch=r['choices'][0]; answer=ch['message'].get('content'); stop=ch.get('finish_reason')
        inp=count(u.get('prompt_tokens')); out=count(u.get('completion_tokens'))
        cached=count((u.get('prompt_tokens_details') or {}).get('cached_tokens'))
        reasoning=count((u.get('completion_tokens_details') or {}).get('reasoning_tokens'))
        complete=stop=='stop'
        if c['provider']=='openrouter' and type(u.get('cost')) in (int,float) and math.isfinite(u['cost']) and u['cost']>=0: cost=u['cost']
    elif fmt=='anthropic':
        answer='\n'.join(x['text'] for x in r['content'] if x.get('type')=='text'); stop=r.get('stop_reason'); complete=stop=='end_turn'
        inp=count(u.get('input_tokens')); out=count(u.get('output_tokens')); cached=count(u.get('cache_read_input_tokens')); reasoning=None
        # Anthropic separates cache reads/writes from ordinary input.
        if inp is not None: inp+= (cached or 0)+(count(u.get('cache_creation_input_tokens')) or 0)
    else:
        answer=r['message'].get('content'); stop=r.get('done_reason'); complete=r.get('done') is True and stop=='stop'
        inp=count(r.get('prompt_eval_count')); out=count(r.get('eval_count')); cached=None; reasoning=None
    o.check(isinstance(answer,str) and len(answer)<=MAX_RESPONSE,'Нет текстового ответа или превышен лимит')
    o.clean(answer)
    estimate=None
    if cost is None and inp is not None and out is not None and 'price_usd_per_million' in c:
        p=c['price_usd_per_million']; estimate=(inp*p['input']+out*p['output'])/1e6
    revision=registry.short(r.get('model'))
    return {'output':answer,'finish_reason':registry.short(stop),'complete':bool(complete and answer.strip()),'returned_model':revision,
            'usage':{'input_tokens':inp,'output_tokens':out,'cached_input_tokens':cached,'reasoning_tokens':reasoning},
            'reported_cost_usd':cost,'estimated_cost_usd':estimate}


def run(plan,state,approve,transport=post):
    preview=validate(plan); o.check(approve==preview['approval_id'],'ID согласования не совпадает с планом')
    # Проверить все credentials до первого вызова. Не сохранять их.
    auths={c['id']:headers(c) for c in plan['candidates']}
    state=o.state_root(state); base=o.under(state,'benchmark-runs'); base.mkdir(mode=0o700,exist_ok=True)
    target=o.under(base,approve); target.mkdir(mode=0o700) # одноразовый ID, повтор требует нового плана
    jobs=[(c,t,n) for c in plan['candidates'] for t in plan['cases'] for n in range(1,plan['repetitions']+1)]
    random.Random(plan.get('seed',0)).shuffle(jobs)
    rows=[{'blind_id':secrets.token_hex(12),'candidate_id':c['id'],'task_id':t['id'],'repetition':n,'status':'not_run'} for c,t,n in jobs]
    meta={'schema_version':1,'plan_id':approve,'baseline_id':plan['baseline_id'],'created_at':o.now().isoformat(),'rows':rows,'phase':'running',
          'routes':preview['routes'],'task_hashes':preview['tasks'],'repetitions':plan['repetitions'],'estimated_budget_usd':plan['estimated_budget_usd'],
          'cases':[{k:v for k,v in t.items() if k in ('id','criteria','critical_checks')} for t in plan['cases']]}
    def persist(): o.atomic(target/'journal.json',o.encoded(meta))
    persist()
    for row,(c,t,n) in zip(rows,jobs):
        row['status']='in_flight'; persist()
        try:
            result=normalize(c,transport(route_url(c),auths[c['id']],payload(c,t)))
            output=result.pop('output')
            raw=output.encode('utf-8'); o.atomic(target/(row['blind_id']+'.txt'),raw)
            row['output_sha256']=o.sha(raw); row['output_characters']=len(output)
            row.update(result); row['status']='completed' if result['complete'] else 'incomplete'; persist()
        except (ValueError,TypeError,KeyError,IndexError,AttributeError,OSError,OverflowError,UnicodeError,RecursionError):
            row['status']='failed_unknown_charge'; meta['phase']='stopped'; persist(); break
        # Если фактическая/оценочная стоимость превысила план на вызов, остановиться, не пытаться наверстать.
        cost=result['reported_cost_usd'] if result['reported_cost_usd'] is not None else result['estimated_cost_usd']
        if cost is None and not ROUTES[c['provider']][3]:
            meta['phase']='stopped_unknown_cost'; persist(); break
        if cost is not None and cost>c['estimated_max_call_usd']+1e-9:
            meta['phase']='stopped_cost'; persist(); break
    else: meta['phase']='finished'; persist()
    return {'plan_id':approve,'phase':meta['phase'],'statuses':{s:sum(r['status']==s for r in rows) for s in ('completed','incomplete','failed_unknown_charge','not_run','in_flight')},'warning':'Не повторяйте незавершённые вызовы автоматически. Факт списания при ошибке неизвестен.'}


def load_run(state, pid):
    o.check(isinstance(pid,str) and len(pid)==64 and all(ch in '0123456789abcdef' for ch in pid),'Некорректный ID плана')
    target=o.under(o.state_root(state),'benchmark-runs/'+pid)
    meta=o.read(o.under(target,'journal.json')); o.check(meta['plan_id']==pid,'Несовпадение ID журнала')
    return target,meta


def blind(state,pid):
    target,meta=load_run(state,pid); cases={c['id']:c for c in meta['cases']}; items=[]
    for r in meta['rows']:
        if r['status'] not in ('completed','incomplete'): continue
        p=o.under(target,r['blind_id']+'.txt'); o.check(p.is_file() and p.stat().st_size<=MAX_RESPONSE*4,'Ответ недоступен')
        raw=p.read_bytes(); o.check(o.sha(raw)==r['output_sha256'],'Контрольная сумма ответа изменилась')
        items.append({'blind_id':r['blind_id'],'task_id':r['task_id'],'repetition':r['repetition'],'output':raw.decode('utf-8'),**{k:cases[r['task_id']][k] for k in ('criteria','critical_checks')}})
    items.sort(key=lambda x:x['blind_id'])
    return {'plan_id':pid,'items':items,'warning':'Модель может сама назвать себя в тексте; судья должен не знать соответствие ID кандидату. Не включайте ответы в общие логи.'}


def summary(state,pid,review):
    target,meta=load_run(state,pid); o.clean(review); require_keys(review,('plan_id','reviewer','ratings'))
    o.check(review['plan_id']==pid,'Оценка относится к другому плану'); text(review['reviewer'],200)
    cases={c['id']:c for c in meta['cases']}; rows={r['blind_id']:r for r in meta['rows']}; ratings={}
    o.check(isinstance(review['ratings'],list),'Ожидается список оценок')
    for rating in review['ratings']:
        require_keys(rating,('blind_id','scores','critical_pass'),('note',)); bid=rating['blind_id']; o.check(bid in rows and bid not in ratings,'Неизвестная или повторная оценка')
        r=rows[bid]; o.check(r['status'] in ('completed','incomplete'),'Нет результата для оценки'); c=cases[r['task_id']]
        p=o.under(target,bid+'.txt'); o.check(p.is_file() and p.stat().st_size<=MAX_RESPONSE*4 and o.sha(p.read_bytes())==r['output_sha256'],'Ответ изменён или отсутствует')
        scores=rating['scores']; checks=rating['critical_pass']; require_keys(scores,c['criteria']); require_keys(checks,c['critical_checks'])
        for v in scores.values(): number(v,0,5)
        o.check(all(type(v) is bool for v in checks.values()),'Критические проверки требуют true/false')
        if 'note' in rating: text(rating['note'],2000)
        ratings[bid]={'quality':sum(scores.values())/len(scores),'passed':r['status']=='completed' and all(checks.values())}
    groups={}
    for r in rows.values(): groups.setdefault(r['candidate_id'],{})[(r['task_id'],r['repetition'])]=r
    matched=set.intersection(*(set(k for k,r in g.items() if r['blind_id'] in ratings) for g in groups.values()))
    results=[]
    for cid,g in sorted(groups.items()):
        rs=[g[k] for k in sorted(matched)]; rr=[ratings[r['blind_id']] for r in rs]; passes=sum(x['passed'] for x in rr)
        costs=[r.get('reported_cost_usd') for r in rs]; estimates=[r.get('estimated_cost_usd') for r in rs]
        total=sum(costs) if rs and all(x is not None for x in costs) else None
        estimate=sum(estimates) if rs and all(x is not None for x in estimates) else None
        results.append({'candidate_id':cid,'matched_runs':len(rs),'planned_runs':len(g),'rated_runs':sum(r['blind_id'] in ratings for r in g.values()),'passes':passes,
                        'pass_rate':passes/len(rs) if rs else None,'mean_quality_0_5':sum(x['quality'] for x in rr)/len(rr) if rr else None,
                        'reported_cost_usd_matched':total,'estimated_cost_usd_matched':estimate,
                        'reported_cost_per_pass_usd_matched':total/passes if total is not None and passes else None,
                        'estimated_cost_per_pass_usd_matched':estimate/passes if estimate is not None and passes else None,
                        'usage_matched':{k:sum(r['usage'][k] for r in rs) if rs and all(r['usage'][k] is not None for r in rs) else None for k in ('input_tokens','output_tokens','cached_input_tokens','reasoning_tokens')},
                        'output_characters_matched':sum(r['output_characters'] for r in rs),
                        'statuses':{s:sum(r['status']==s for r in g.values()) for s in ('completed','incomplete','not_run','in_flight','failed_unknown_charge')}})
    return {'plan_id':pid,'baseline_id':meta['baseline_id'],'phase':meta['phase'],'reviewer':review['reviewer'],'routes':meta['routes'],'task_hashes':meta['task_hashes'],'results':results,'warning':'Только описательные сопоставимые оценки. Критические нарушения не компенсируются стилем; пропуски не нули. Расход на несопоставленные или неизвестно оплаченные вызовы не входит в стоимость matched. Скорость не оценивается.'}


def main():
    o.localize_cli(); p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True,title='Команды')
    specs={'preview':('plan',),'run':('plan','state','approve'),'blind':('state','id'),'summary':('state','id','review')}
    for cmd,fields in specs.items():
        q=sub.add_parser(cmd,help={'preview':'Проверить и показать план','run':'Выполнить согласованный план','blind':'Выдать слепой пакет оценивания','summary':'Сравнить оценки с исходной моделью'}[cmd])
        for f in fields: q.add_argument('--'+f,required=True,help={'plan':'Файл плана JSON','state':'Закрытый каталог состояния','approve':'Точный ID подтверждения','id':'ID испытания','review':'Файл оценок JSON'}[f])
    a=p.parse_args()
    try:
        if a.cmd=='preview': out=validate(o.read(a.plan))
        elif a.cmd=='run': out=run(o.read(a.plan),a.state,a.approve)
        elif a.cmd=='blind': out=blind(a.state,a.id)
        else: out=summary(a.state,a.id,o.read(a.review))
        print(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False)); return 0
    except (ValueError,TypeError,KeyError,OSError,IndexError,AttributeError,OverflowError,RecursionError):
        print(json.dumps({'error':'Операция отклонена: проверьте схему, согласование, доступ и закрытый каталог. Повторный запуск того же плана запрещён.'},ensure_ascii=False)); return 1

if __name__=='__main__': raise SystemExit(main())
