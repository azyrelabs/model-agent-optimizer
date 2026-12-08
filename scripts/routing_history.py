#!/usr/bin/env python3
"""Ручной подбор маршрута, импорт наблюдений и калибровка предпочтений; без сети и изменения агентов."""
import argparse
from collections import defaultdict
from fractions import Fraction as F
from itertools import product
import json
import re

import optimizer as o
import system_optimizer as s

CLASSES = ('simple', 'standard', 'complex')


def digest(x):
    return o.sha(json.dumps(x, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode())


def hash_id(x):
    o.check(type(x) is str and re.fullmatch('[a-f0-9]{64}', x) is not None, 'Ожидается SHA-256')
    return x


def version(x):
    o.check(type(x) is int and x == 1, 'Неподдерживаемая версия схемы')


def timepoint(x):
    o.check(type(x) is str, 'Ожидается дата с часовым поясом')
    t = o.timestamp(x)
    o.check(t <= o.now(), 'Дата наблюдения находится в будущем')
    return t


def label(x):
    o.check(type(x) is str and 0 < len(x) <= 300 and not any(ord(c) < 32 for c in x), 'Некорректный технический идентификатор')
    return x


def policy_preview(plan, policy):
    e = s.Engine(plan)
    o.clean(policy)
    s.keys(policy, ('schema_version','system_plan_id','rules'))
    version(policy['schema_version'])
    o.check(policy['system_plan_id'] == e.plan_id, 'Политика относится к другому системному плану')
    s.keys(policy['rules'], e.names)
    for agent, rules in policy['rules'].items():
        s.keys(rules, CLASSES)
        for rule in rules.values():
            s.keys(rule, ('candidates','evidence'))
            s.evidence(rule['evidence'])
            ids = s.seq(rule['candidates'],1,10)
            for c in ids:
                o.ident(c)
                o.check(c in e.cs[agent] and c not in e.excluded[agent], 'Недопустимый кандидат маршрута')
            o.check(len(set(ids)) == len(ids), 'Повтор кандидата маршрута')
    return {'approval_id':digest(policy),'policy':policy,'configuration_written':False,
            'warning':'Порядок кандидатов задан пользователем/исследованием; это не автоматическая проверка качества по классу. Нужна системная симуляция смеси классов и повторов.'}


def route(plan, policy, snapshot, agent, task_class, approve):
    preview = policy_preview(plan, policy)
    o.check(approve == preview['approval_id'], 'Не согласован точный ID политики')
    e = s.Engine(plan)
    o.clean(snapshot)
    s.keys(snapshot, ('schema_version','policy_id','checked_at','remaining_after_reserve','availability','evidence'))
    version(snapshot['schema_version']); s.evidence(snapshot['evidence'])
    o.check(snapshot['policy_id'] == approve, 'Снимок относится к другой политике')
    o.check((o.now()-timepoint(snapshot['checked_at'])).total_seconds() <= 3600, 'Снимок старше часа; подтвердите остатки и доступность повторно')
    s.keys(snapshot['remaining_after_reserve'], e.pools)
    balances = {p:None if v is None else s.number(v,0,10**15) for p,v in snapshot['remaining_after_reserve'].items()}
    # Снимок остатка не должен расширять согласованные лимиты плана ни в одном сценарии.
    for p,v in balances.items():
        o.check(v is None or v <= min(e.caps[scenario,p] for scenario in e.scenarios), 'Остаток превышает консервативный лимит плана')
    o.check(agent in e.names and task_class in CLASSES, 'Неизвестный агент или класс задачи')
    s.keys(snapshot['availability'], e.names)
    for a,items in snapshot['availability'].items():
        o.check(type(items) is dict and set(items) <= set(e.cs[a]), 'Неизвестный кандидат в снимке')
        o.check(all(type(v) is str and v in ('available','unavailable','unknown') for v in items.values()), 'Недопустимый статус доступности')
    attempts=[]
    def result(status, **extra):
        return {'status':status,'policy_id':approve,'agent':agent,'task_class':task_class,'considered':attempts,
                'executed':False,'configuration_written':False,'quota_reserved':False,**extra}
    for c in policy['rules'][agent][task_class]['candidates']:
        candidate=e.cs[agent][c]
        state=snapshot['availability'][agent].get(c,'unknown')
        if state=='unknown':
            attempts.append({'candidate':c,'reason':'access_unknown'}); return result('needs_confirmation')
        if state=='unavailable':
            attempts.append({'candidate':c,'reason':'unavailable'}); continue
        required={p:s.interval(v,10**12)[1] for p,v in candidate['usage_per_call'].items()}
        if any(v>0 and balances[p] is not None and v>balances[p] for p,v in required.items()):
            attempts.append({'candidate':c,'reason':'insufficient_quota'}); continue
        if any(v>0 and balances[p] is None for p,v in required.items()):
            attempts.append({'candidate':c,'reason':'quota_unknown'}); return result('needs_confirmation')
        return result('proposed',candidate=c,model_id=candidate['model_id'],route_id=candidate['route_id'],settings=candidate['settings'],
                      estimated_upper={p:float(v) for p,v in required.items()},fallback=bool(attempts),evidence=policy['rules'][agent][task_class]['evidence'])
    return result('no_eligible_route')


def validate_batch(batch):
    o.clean(batch); s.keys(batch, ('schema_version','events')); version(batch['schema_version'])
    events=s.unique(s.seq(batch['events'],1,500))
    for ev in events.values():
        s.keys(ev, ('id','observed_at','project','agent','client','client_version','model_id','model_revision','route_id','settings_sha256','task_class','profile','outcome','calls','revisions','usage','evidence'))
        timepoint(ev['observed_at'])
        for k in ('project','agent','profile'): o.ident(ev[k])
        for k in ('client','client_version','model_id','model_revision','route_id'): label(ev[k])
        hash_id(ev['settings_sha256']); s.evidence(ev['evidence'])
        o.check(ev['task_class'] in CLASSES and ev['outcome'] in ('accepted','rejected','unknown'), 'Неизвестный класс или исход')
        for k in ('calls','revisions'):
            o.check(type(ev[k]) is int and 0 <= ev[k] <= 100000,'Некорректный счётчик')
        o.check(1 <= ev['calls'] and ev['revisions'] <= ev['calls'], 'Некорректное число вызовов или доработок')
        o.check(type(ev['usage']) is dict and 1 <= len(ev['usage']) <= 30, 'Нужны единицы расхода')
        for pool,usage in ev['usage'].items():
            o.ident(pool); s.keys(usage, ('unit','value')); o.ident(usage['unit'])
            if usage['value'] is not None: s.number(usage['value'],0,10**15)
    return events


def history_preview(batch):
    validate_batch(batch)
    return {'approval_id':digest(batch),'batch':batch,'stored':False}


def load_history(state):
    directory=o.under(state,'performance-history')
    if not directory.exists(): return []
    o.check(directory.is_dir(), 'Некорректное хранилище истории')
    paths=sorted(directory.glob('*.json'))
    o.check(len(paths)<=200,'Слишком много пакетов; согласуйте архивирование')
    events={}
    for p in paths:
        obj=o.read(p); hash_id(p.stem)
        o.check(digest(obj)==p.stem,'Контрольная сумма пакета истории не совпадает')
        for k,ev in validate_batch(obj).items():
            o.check(k not in events,'Повтор ID наблюдения в истории'); events[k]=ev
    return list(events.values())


def import_history(batch, state_path, approve):
    events=validate_batch(batch); pid=digest(batch)
    o.check(approve==pid,'Не согласован точный ID пакета наблюдений')
    state=o.state_root(state_path)
    with o.project_lock(state,require=True):
        existing=load_history(state)
        o.check(not set(events).intersection(ev['id'] for ev in existing),'Наблюдения уже существуют; повторный импорт запрещён')
        d=o.under(state,'performance-history'); d.mkdir(mode=0o700,exist_ok=True)
        o.check(len(list(d.glob('*.json')))<200,'Достигнут предел пакетов истории')
        path=o.under(d,pid+'.json'); o.check(not path.exists(),'Пакет уже сохранён')
        o.atomic(path,o.encoded(batch))
    return {'batch_id':pid,'imported':len(events),'stored':True}


GROUP_FIELDS=('project','agent','client','client_version','model_id','model_revision','route_id','settings_sha256','task_class','profile')


def summarize(events):
    groups=defaultdict(list)
    for ev in events: groups[tuple(ev[k] for k in GROUP_FIELDS)].append(ev)
    result=[]
    for group, rows in sorted(groups.items()):
        accepted=sum(x['outcome']=='accepted' for x in rows)
        unknown=sum(x['outcome']=='unknown' for x in rows)
        resources={}
        for p in sorted({p for x in rows for p in x['usage']}):
            values=[x['usage'].get(p) for x in rows]
            units={v['unit'] for v in values if v is not None}
            complete=len(units)==1 and all(v is not None and v['value'] is not None for v in values)
            total=sum((F(str(v['value'])) for v in values),F(0)) if complete else None
            resources[p]={'unit':next(iter(units)) if len(units)==1 else None,'total':float(total) if complete else None,
                          'per_accepted':float(total/accepted) if complete and accepted and not unknown else None,'complete':complete}
        result.append(dict(zip(GROUP_FIELDS,group),observations=len(rows),accepted=accepted,rejected=len(rows)-accepted-unknown,unknown=unknown,
                           acceptance_rate=accepted/len(rows) if not unknown else None,calls=sum(x['calls'] for x in rows),
                           revisions=sum(x['revisions'] for x in rows),resources=resources,
                           first_observed_at=min(rows,key=lambda x:o.timestamp(x['observed_at']))['observed_at'],
                           last_observed_at=max(rows,key=lambda x:o.timestamp(x['observed_at']))['observed_at'],
                           evidence=sorted({v for x in rows for v in x['evidence']})))
    return {'groups':result,'warning':'Наблюдения не являются рандомизированным экспериментом. Неизвестный исход не считается отказом. Набор задач и период могут различаться.'}


def calibrate(data):
    o.clean(data)
    s.keys(data,('schema_version','profile','baseline_weights','pairs'))
    version(data['schema_version']); o.ident(data['profile'])
    base=data['baseline_weights']; o.check(type(base) is dict and 2<=len(base)<=5,'Нужно от двух до пяти критериев')
    names=sorted(base)
    for k in names:
        o.ident(k); o.check(not re.search(r'(?i)speed|latency|throughput|time|cost|resource|price|budget|quota',k),'Калибруются только критерии качества, не скорость или ресурсы')
        o.check(type(base[k]) is int and 0<=base[k]<=100,'Вес должен быть целым процентом')
    o.check(sum(base.values())==100,'Сумма весов должна быть 100')
    pairs=s.unique(s.seq(data['pairs'],1,200)); train=[]; hold=[]; seen=set()
    for pair in pairs.values():
        s.keys(pair,('id','split','left','right','preference'))
        o.check(pair['split'] in ('train','holdout') and pair['preference'] in ('left','right','tie'),'Некорректное предпочтение')
        vectors=[]
        for side in ('left','right'):
            row=pair[side]; s.keys(row,names)
            vectors.append(tuple(s.number(row[k],0,100) for k in names))
        signature=tuple(sorted(vectors)); o.check(signature not in seen,'Повтор пары критериев; не дублируйте наблюдения между выборками'); seen.add(signature)
        target={'left':1,'right':-1,'tie':0}[pair['preference']]
        item=(tuple(a-b for a,b in zip(*vectors)),target)
        (train if pair['split']=='train' else hold).append(item)
    if len(train)<5 or len(hold)<3:
        return {'status':'insufficient_data','train_count':len(train),'holdout_count':len(hold),'proposed_weights':None}
    def score(w,rows):
        hit=0
        for x,y in rows:
            v=sum(a*b for a,b in zip(x,w)); hit+=((v>0)-(v<0)==y)
        return hit
    baseline=tuple(base[k] for k in names)
    # Сетка 10 процентных пунктов; базовая конфигурация тоже кандидат.
    weights=[w+(100-sum(w),) for w in product(range(0,101,10),repeat=len(names)-1) if sum(w)<=100]
    if baseline not in weights: weights.append(baseline)
    best=min(weights,key=lambda w:(-score(w,train),sum(abs(a-b) for a,b in zip(w,baseline)),w))
    bt, bh=score(baseline,train),score(baseline,hold); nt,nh=score(best,train),score(best,hold)
    # Контрольная выборка только для проверки уже выбранного кандидата; не подбираем по ней.
    recommend=best!=baseline and nt>bt and nh>bh
    return {'status':'proposal' if recommend else 'keep_baseline','profile':data['profile'],'baseline_weights':base,
            'candidate_weights':dict(zip(names,best)),'proposed_weights':dict(zip(names,best)) if recommend else None,
            'train':{'count':len(train),'baseline_agreements':bt,'candidate_agreements':nt},
            'holdout':{'count':len(hold),'baseline_agreements':bh,'candidate_agreements':nh},
            'searched':len(weights),'speed_weight':0,'saved':False,
            'warning':'Согласие с выбранными парами, не доказательство общего улучшения. Не меняет обязательные проверки, глобальные веса или бюджет; требует согласия пользователя.'}


def main():
    o.localize_cli()
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True,title='Команды')
    for name in ('route-preview','route','history-preview','history-import','history-summary','calibrate'):
        q=sub.add_parser(name)
        if name.startswith('route'):
            q.add_argument('--plan',required=True); q.add_argument('--policy',required=True)
        if name=='route':
            for flag in ('snapshot','agent','task-class','approve'): q.add_argument('--'+flag,required=True)
        if name in ('history-preview','history-import','calibrate'): q.add_argument('--input',required=True)
        if name in ('history-import','history-summary'): q.add_argument('--state',required=True)
        if name=='history-import': q.add_argument('--approve',required=True)
    a=p.parse_args()
    try:
        if a.cmd=='route-preview': out=policy_preview(o.read(a.plan),o.read(a.policy))
        elif a.cmd=='route': out=route(o.read(a.plan),o.read(a.policy),o.read(a.snapshot),a.agent,a.task_class,a.approve)
        elif a.cmd=='history-preview': out=history_preview(o.read(a.input))
        elif a.cmd=='history-import': out=import_history(o.read(a.input),a.state,a.approve)
        elif a.cmd=='history-summary': out=summarize(load_history(o.state_root(a.state)))
        else: out=calibrate(o.read(a.input))
        print(json.dumps(out,ensure_ascii=False,indent=2,allow_nan=False)); return 0
    except (ValueError,TypeError,KeyError,OverflowError,OSError) as exc:
        print(json.dumps({'error':str(exc) if isinstance(exc,ValueError) else 'Некорректный вход или ошибка чтения/записи'},ensure_ascii=False)); return 1


if __name__=='__main__': raise SystemExit(main())
