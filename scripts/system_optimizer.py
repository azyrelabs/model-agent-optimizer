#!/usr/bin/env python3
"""Локальный расчёт допустимых конфигураций системы; без сети и записи."""
import argparse
from collections import Counter, defaultdict
from fractions import Fraction as F
from functools import lru_cache
from itertools import product
import json
import math

import optimizer as o

MAX_COMBINATIONS = 10000
MAX_AGENTS = 24
MAX_PARETO_OUTPUT = 30


def keys(x, required, optional=()):
    o.check(type(x) is dict and set(required) <= x.keys() <= set(required) | set(optional),
            'Неполная схема или неизвестное поле')


def number(x, low=0, high=10**12):
    o.check(type(x) in (int, float) and math.isfinite(x) and low <= x <= high,
            'Число вне допустимого диапазона')
    v = F(str(x))
    o.check(v.denominator <= 10**9, 'Слишком высокая точность входного числа (знаменатель больше 10^9)')
    return v


def seq(x, low, high):
    o.check(type(x) is list and low <= len(x) <= high, 'Недопустимый размер списка')
    return x


def unique(items):
    out = {}
    for item in items:
        o.check(type(item) is dict, 'Ожидается объект')
        name = o.ident(item.get('id'))
        o.check(name not in out, 'Повторяющийся ID')
        out[name] = item
    return out


def interval(x, high):
    if x is None:
        return None
    keys(x, ('low', 'high'))
    lo, hi = number(x['low'], 0, high), number(x['high'], 0, high)
    o.check(lo <= hi, 'Неверный интервал')
    return lo, hi


def evidence(x):
    seq(x, 1, 50)
    for v in x:
        o.ident(v)


def validate(plan):
    o.clean(plan)
    keys(plan, ('schema_version','agents','pools','scenarios'), ('notes',))
    o.check(type(plan['schema_version']) is int and plan['schema_version'] == 1, 'Неподдерживаемая версия схемы')
    agents = unique(seq(plan['agents'], 1, MAX_AGENTS))
    pools = unique(seq(plan['pools'], 1, 20))
    scenarios = unique(seq(plan['scenarios'], 1, 5))
    windows = set()
    for p in pools.values():
        keys(p, ('id','window','unit','limits','reserve','weight','evidence'))
        windows.add(o.ident(p['window'])); o.ident(p['unit'])
        keys(p['limits'], scenarios)
        for v in p['limits'].values(): number(v, 0, 10**15)
        number(p['reserve'], 0, 1); number(p['weight'], 0.000001, 1000); evidence(p['evidence'])
    o.check(len(windows) <= 5, 'Слишком много окон нагрузки')
    all_candidates = {}
    for a in agents.values():
        keys(a, ('id','weight','baseline','min_fit','min_reliability','candidates'))
        number(a['weight'], 0.000001, 1000); number(a['min_fit'],0,100); number(a['min_reliability'],0,100)
        cs = unique(seq(a['candidates'], 1, 30)); all_candidates[a['id']] = cs
        o.check(a['baseline'] in cs, 'Исходная конфигурация отсутствует')
        for c in cs.values():
            keys(c, ('id','model_id','route_id','settings','access_confirmed','compatible','critical_pass','fit','reliability','usage_per_call','evidence'), ('evidence_confidence',))
            for k in ('model_id','route_id'):
                o.check(type(c[k]) is str and 0 < len(c[k]) <= 300, 'Недопустимый идентификатор модели или маршрута')
            o.check(type(c['settings']) is dict, 'Настройки должны быть объектом')
            for k in ('access_confirmed','compatible','critical_pass'):
                o.check(c[k] is None or type(c[k]) is bool, 'Ожидается true, false или null')
            interval(c['fit'],100); interval(c['reliability'],100)
            keys(c['usage_per_call'], pools)
            for x in c['usage_per_call'].values(): interval(x,10**12)
            evidence(c['evidence'])
            if c.get('evidence_confidence') is not None: number(c['evidence_confidence'],0,100)
    for s in scenarios.values():
        keys(s, ('id','roots_by_window','edges','evidence'))
        keys(s['roots_by_window'], windows); evidence(s['evidence'])
        for r in s['roots_by_window'].values():
            o.check(type(r) is dict and r and set(r) <= set(agents), 'Неизвестный или отсутствующий корневой агент')
            for v in r.values(): number(v,0,10**12)
        seen=set()
        for e in seq(s['edges'],0,MAX_AGENTS**2):
            keys(e, ('caller','callee','calls_per_call'), ('by_candidate',))
            u,v=e['caller'],e['callee']
            o.check(u in agents and v in agents and (u,v) not in seen,'Неизвестная или повторная связь'); seen.add((u,v))
            number(e['calls_per_call'],0,1000)
            b=e.get('by_candidate',{})
            o.check(type(b) is dict and set(b) <= set(all_candidates[u]), 'Неизвестный вариант вызывающего агента')
            for val in b.values(): number(val,0,1000)
    return agents,pools,scenarios,all_candidates


def rejection(a,c):
    for k in ('access_confirmed','compatible','critical_pass'):
        if c[k] is not True: return k+'_unknown' if c[k] is None else k+'_failed'
    for k,threshold in (('fit','min_fit'),('reliability','min_reliability')):
        x=interval(c[k],100)
        if x is None: return k+'_unknown'
        if x[0]<number(a[threshold],0,100): return k+'_below_minimum'
    if any(v is None for v in c['usage_per_call'].values()): return 'usage_unknown'
    return None


@lru_cache(maxsize=256)
def calls(names, roots, edges):
    """Точное решение x=b+Ax. Положительный сертификат y=1+Ay доказывает сходимость."""
    links=defaultdict(list)
    for u,v,k in edges:
        if k: links[u].append(v)
    reached={u for u,b in roots if b}; stack=list(reached)
    while stack:
        for v in links[stack.pop()]:
            if v not in reached: reached.add(v); stack.append(v)
    active=[u for u in names if u in reached]; n=len(active); idx={u:i for i,u in enumerate(active)}
    b=dict(roots)
    m=[[F(i==j) for j in range(n)]+[b.get(u,F(0)),F(1)] for i,u in enumerate(active)]
    for u,v,k in edges:
        if u in idx and v in idx: m[idx[v]][idx[u]]-=k
    for col in range(n):
        pivot=next((i for i in range(col,n) if m[i][col]),None)
        if pivot is None: return None
        m[col],m[pivot]=m[pivot],m[col]
        d=m[col][col]; m[col]=[x/d for x in m[col]]
        for i in range(n):
            if i==col or not m[i][col]: continue
            d=m[i][col]; m[i]=[x-d*y for x,y in zip(m[i],m[col])]
    if any(row[-1]<1 or row[-2]<0 for row in m): return None
    return tuple((u,m[idx[u]][-2] if u in idx else F(0)) for u in names)


class Engine:
    def __init__(self,plan):
        self.agents,self.pools,self.scenarios,self.cs=validate(plan)
        self.names=tuple(sorted(self.agents))
        self.plan_id=o.sha(o.encoded(plan))
        self.excluded={a:{c:reason for c,v in self.cs[a].items() if (reason:=rejection(self.agents[a],v))} for a in self.names}
        self.weights={a:number(self.agents[a]['weight'],0.000001,1000) for a in self.names}
        self.pweights={p:number(v['weight'],0.000001,1000) for p,v in self.pools.items()}
        self.caps={(s,p):number(v['limits'][s],0,10**15)*(1-number(v['reserve'],0,1)) for s in self.scenarios for p,v in self.pools.items()}
        self.roots={(s,w):tuple(sorted((a,number(v)) for a,v in r.items())) for s,x in self.scenarios.items() for w,r in x['roots_by_window'].items()}
        self.edges={s:[(e['caller'],e['callee'],number(e['calls_per_call'],0,1000),{c:number(v,0,1000) for c,v in e.get('by_candidate',{}).items()}) for e in x['edges']] for s,x in self.scenarios.items()}

    def evaluate(self,selection,detail=False):
        keys(selection,self.names)
        for a,c in selection.items():
            o.check(type(c) is str and c in self.cs[a],'Неизвестный вариант агента')
        rejected={a:self.excluded[a][c] for a,c in selection.items() if c in self.excluded[a]}
        if rejected: return {'selection':selection,'feasible':False,'reason':'candidate_rejected','excluded':rejected}
        cs={a:self.cs[a][c] for a,c in selection.items()}
        weight=sum(self.weights.values())
        fit=sum(self.weights[a]*interval(c['fit'],100)[0] for a,c in cs.items())/weight
        rel=sum(self.weights[a]*interval(c['reliability'],100)[0] for a,c in cs.items())/weight
        peaks={p:F(0) for p in self.pools}; scenarios={}; violations=[]
        for s in self.scenarios:
            ed=tuple((u,v,opts.get(selection[u],k)) for u,v,k,opts in self.edges[s])
            loads={}
            for (sid,w),r in self.roots.items():
                if sid!=s: continue
                x=calls(self.names,r,ed)
                if x is None: return {'selection':selection,'feasible':False,'reason':'nonconvergent_graph','scenario':s,'window':w}
                loads[w]=dict(x)
            usage={}
            for p,pool in self.pools.items():
                lo=sum(loads[pool['window']][a]*interval(c['usage_per_call'][p],10**12)[0] for a,c in cs.items())
                hi=sum(loads[pool['window']][a]*interval(c['usage_per_call'][p],10**12)[1] for a,c in cs.items())
                cap=self.caps[s,p]
                if hi>cap: violations.append({'scenario':s,'pool':p,'estimated_upper':float(hi),'available':float(cap)})
                if cap: peaks[p]=max(peaks[p],hi/cap)
                if detail: usage[p]={'low':float(lo),'high':float(hi),'available':float(cap),'unit':pool['unit'],'window':pool['window'],'headroom_at_high':float(cap-hi)}
            if detail: scenarios[s]={'calls_by_window':{w:{a:float(v) for a,v in x.items()} for w,x in loads.items()},'usage':usage}
        if violations:
            return {'selection':selection,'feasible':False,'reason':'budget_exceeded','violations':violations,'scenarios':scenarios,'fit_lower':fit,'reliability_lower':rel} if detail else {'feasible':False,'reason':'budget_exceeded'}
        pressure=sum(self.pweights[p]*v for p,v in peaks.items())/sum(self.pweights.values())
        confidence=min(number(c['evidence_confidence'],0,100) for c in cs.values()) if all(c.get('evidence_confidence') is not None for c in cs.values()) else None
        out={'selection':selection,'feasible':True,'fit_lower':fit,'reliability_lower':rel,'resource_pressure':pressure,'evidence_confidence':confidence}
        if detail:
            out.update(scenarios=scenarios,pool_peak_pressure=peaks,fit_upper=sum(self.weights[a]*interval(c['fit'],100)[1] for a,c in cs.items())/weight,reliability_upper=sum(self.weights[a]*interval(c['reliability'],100)[1] for a,c in cs.items())/weight,configurations={a:{k:c[k] for k in ('model_id','route_id','settings','evidence')} for a,c in cs.items()})
        return out

    def solve(self):
        choices=[sorted(set(self.cs[a])-set(self.excluded[a])) for a in self.names]
        n=math.prod(map(len,choices)); baseline=self.evaluate({a:self.agents[a]['baseline'] for a in self.names},True)
        out={'plan_id':self.plan_id,'search_space':n,'baseline':baseline,'excluded_candidates':self.excluded,'evaluated':0,'feasible_count':0}
        if n>MAX_COMBINATIONS:
            return dict(out,status='search_limit',limit=MAX_COMBINATIONS,warning='Сократите доказательно набор кандидатов; глобальный оптимум не вычислен.')
        # Ограничение объёма вычислений с учётом размерности графов.
        complexity=n*len(self.roots)*len(self.names)**3
        if complexity>20_000_000:
            return dict(out,status='search_limit',work_estimate=complexity,work_limit=20_000_000,warning='Слишком большой объём точного поиска; глобальный оптимум не вычислен.')
        feasible=[]; reasons=Counter()
        for values in product(*choices):
            r=self.evaluate(dict(zip(self.names,values)))
            if r['feasible']: feasible.append(r)
            else: reasons[r['reason']]+=1
        out.update(evaluated=n,feasible_count=len(feasible),infeasible_reasons=dict(reasons))
        if not feasible: return dict(out,status='no_feasible_configuration')
        def score(r,mode):
            q,rly,p=r['fit_lower'],r['reliability_lower'],r['resource_pressure']
            return {'quality':(5*q+3*rly)/8,'balanced':(5*q+3*rly+2*100*(1-p))/10,'economy':(15*q+9*rly+16*100*(1-p))/40}[mode]
        out['recommendations']={}
        for mode in ('quality','balanced','economy'):
            # Равенство: сопоставимая уверенность, меньшая нагрузка, затем детерминированный ID, не скорость.
            top_score=max(score(r,mode) for r in feasible)
            tied=[r for r in feasible if score(r,mode)==top_score]
            ties=len(tied)
            comparable_confidence=all(r['evidence_confidence'] is not None for r in tied)
            best=min(tied,key=lambda r:(-r['evidence_confidence'] if comparable_confidence else 0,r['resource_pressure'],tuple(r['selection'].values())))
            d=self.evaluate(best['selection'],True); d.update(score=score(best,mode),score_ties=ties,evidence_tiebreak_available=comparable_confidence)
            out['recommendations'][mode]=d
        front=pareto(feasible)
        out.update(status='complete',pareto_count=len(front),pareto_truncated=len(front)>MAX_PARETO_OUTPUT,
                   pareto=front[:MAX_PARETO_OUTPUT])
        return out


def pareto(rows):
    """Граница по трём координатам: fit, reliability, давление. Равные точки объединяются."""
    rels=sorted({r['reliability_lower'] for r in rows},reverse=True); indexes={r:i+1 for i,r in enumerate(rels)}
    tree=[None]*(len(rels)+1); front=[]
    for row in sorted(rows,key=lambda r:(-r['fit_lower'],-r['reliability_lower'],r['resource_pressure'],tuple(r['selection'].values()))):
        i=indexes[row['reliability_lower']]; j=i; p=row['resource_pressure']; best=None
        while j:
            if tree[j] is not None: best=tree[j] if best is None else min(best,tree[j])
            j-=j&-j
        if best is not None and best<=p: continue
        front.append(row)
        while i<len(tree):
            tree[i]=p if tree[i] is None else min(p,tree[i]); i+=i&-i
    return front


def safe_output(x):
    if isinstance(x,F): return float(x)
    if isinstance(x,dict): return {k:safe_output(v) for k,v in x.items()}
    if isinstance(x,list): return [safe_output(v) for v in x]
    return x


def main():
    o.localize_cli()
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='cmd',required=True,title='Команды')
    for cmd,helptext in (('solve','Точный поиск в ограниченном наборе'),('simulate','Расчёт выбранной конфигурации'),('compare','Сравнение двух выбранных конфигураций')):
        sp=sub.add_parser(cmd,help=helptext); sp.add_argument('--input',required=True,help='План JSON')
        if cmd=='simulate': sp.add_argument('--selection',required=True,help='JSON выбора ID для каждого агента')
        if cmd=='compare':
            sp.add_argument('--before',required=True,help='Исходный выбор JSON'); sp.add_argument('--after',required=True,help='Новый выбор JSON')
    a=p.parse_args()
    try:
        e=Engine(o.read(a.input))
        if a.cmd=='solve': out=e.solve()
        elif a.cmd=='simulate': out=e.evaluate(o.read(a.selection),True)
        else:
            before=e.evaluate(o.read(a.before),True); after=e.evaluate(o.read(a.after),True)
            out={'before':before,'after':after,'delta':{k:after[k]-before[k] for k in ('fit_lower','reliability_lower','resource_pressure')} if before['feasible'] and after['feasible'] else None}
        out['plan_id']=e.plan_id
        out['warning']='Расчёт по предоставленным оценкам, не проверка доступа, не гарантия квот и не разрешение на запись. Скорость 0%.' if 'warning' not in out else out['warning']+' Скорость 0%.'
        print(json.dumps(safe_output(out),ensure_ascii=False,indent=2,allow_nan=False))
        return 0
    except (ValueError,TypeError,KeyError,OverflowError,OSError) as exc:
        print(json.dumps({'error':str(exc) if isinstance(exc,ValueError) else 'Некорректный вход или ошибка чтения'},ensure_ascii=False)); return 1


if __name__=='__main__': raise SystemExit(main())
