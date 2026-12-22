"""主控与四个本地规则 Agent。执行记录只在一次请求内传递。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from time import perf_counter
from uuid import uuid4
import re
from retrieval import ARTICLE, NUM, GROUPS, concepts, docs, exact, search, terms, visible

NAMES = {'contract':'合同与材料审阅','law':'法律法规','case':'案例分析','procedure':'诉讼流程'}
CHECKS = [
    ('交付期限',r'交货|交付|到货|交付日|发货|交期','核对约定日期、变更记录和实际签收时间。'),
    ('违约金',r'违约金|逾期|迟延|违约责任|滞纳金','核实起算日、计算基数、计费周期及实际损失。'),
    ('责任上限',r'不超过|上限|封顶|限额','确认上限适用于哪些责任及是否存在例外。'),
    ('价款与支付',r'价款|支付|付款|尾款|货款|金额','区分合同总价、到期款和未履行部分的金额。'),
    ('不可抗力',r'不可抗力|免责|免除责任','核对免责范围、通知期限和证明，不推定已发生。'),
    ('验收',r'验收|签收','区分签收与验收，核实异议期限。'),
    ('解除合同',r'解除|终止|解约','核实解除条件、催告和通知送达记录。'),
    ('争议解决',r'仲裁|法院|管辖','对照约定机构、适用范围和其他争议解决条款。'),
]


def classify(q, material=''):
    domains = []
    review = bool(material.strip() or re.search('审阅|审查|这份|本合同|合同条款|检查合同|合同风险|上传|提取|分析合同|合同纠纷|梳理条款|根据合同|合同审|合同中|合同第',q))
    if review:
        domains.append('contract')
    if re.search('法规|法律|法条|法定|司法解释|民法典|依据|诉讼时效', q) or ARTICLE.search(re.sub(r'(?:合同|协议)(?:的)?第'+NUM+r'条', '', q)):
        domains.append('law')
    if re.search('类案|案例|裁判|判例|类似案件|相似案件|判决|胜诉',q):
        domains.append('case')
    if re.search('诉讼(?!时效)|流程|立案|开庭|庭审|上诉|起诉|举证|保全|交接表|二审|质证',q):
        domains.append('procedure')
    return domains or ['law']


def result(state, summary, evidence=None, tool='', **kwargs):
    return dict(state=state, summary=summary, evidence=evidence or [], tool=tool, **kwargs)


def review(q, text, label):
    if not text.strip():
        return result('no_evidence','请把合同或案件原文粘贴到材料栏，或载入虚构采购合同。')
    refs, focuses, seen = [], [], set()
    lines = text.splitlines()
    index = {}
    for i,line in enumerate(lines,1):
        for header in re.finditer(r'(?:^|[。；])\s*(第'+NUM+r'条)', line):
            index.setdefault(header[1],[]).append(i)
    question_terms = terms(q)
    for line_no, line in enumerate(lines,1):
        # 同一行内多条合同仍可分别定位；“违反第二条”不是新条款。
        for m in re.finditer(r'.+?(?=(?<=[。；])\s*第'+NUM+r'条|$)', line):
            block = m.group().strip()
            if not block:
                continue
            head = re.match('第'+NUM+'条',block)
            if line_no == 1 and not head and re.fullmatch(r'.{0,20}合同(?:（.*）)?',block):
                continue
            hits = [(k,note) for k,p,note in CHECKS if re.search(p,block)]
            requested = head and head.group() in q
            if not requested and not hits and not (question_terms.keys() & terms(block).keys()):
                continue
            loc = f'第 {line_no} 行' + (f' / {head.group()}' if head else '')
            tags = [k for k,_ in hits]
            if '交付期限' in tags and '违约金' in tags:
                focuses.append('延期交付')
            focuses += tags
            notes = [note for k,note in hits if k not in seen]
            for link in dict.fromkeys(re.findall('第'+NUM+'条',block[head.end() if head else 0:])):
                positions = index.get(link,[])
                notes.append(f'关联{link}：' + (f'见第 {positions[0]} 行。' if len(positions)==1 else '未唯一定位，请核对原件。'))
            seen.update(tags)
            refs.append(dict(id=f'D{len(refs)+1:02}',title=label,location=loc,source='仅本次请求',
                             version='',text=block,domain='contract',tags=' '.join(tags),
                             note=' '.join(notes) or '核对该段原文与上下文。'))
    if not refs:
        return result('no_evidence','未定位到相关条款或段落。请补充可读原文及具体争点。')
    missing = [k for k in ('交付期限','违约金','责任上限','不可抗力') if k not in seen]
    focuses = list(dict.fromkeys(focuses))
    summary = f'定位到 {len(refs)} 处材料。' + ('核对主题：'+'、'.join(focuses)+'。' if focuses else '')
    if missing and '合同' in text+q:
        summary += '未识别到以下主题，请回看全文：'+'、'.join(missing)+'。'
    summary += '仅作线索定位，不代表完整审查，也不能据此确认已发生违约。'
    return result('success',summary,refs,'逐行扫描与条款定位',focus=focuses)


def review_bundle(q, files):
    """Keep clause references and line numbers local to each source document."""
    refs, topics, unlocated = [], [], []
    for number, item in enumerate(files, 1):
        part = review(q, item['text'], item['name'])
        if not part['evidence']:
            unlocated.append(item['name'])
        for ref in part['evidence']:
            refs.append(dict(ref, id=f'D{len(refs)+1:02}', document=number))
        topics.extend(part.get('focus', []))
    if not refs:
        return result('no_evidence', '未定位到相关材料。请核对原文或补充争点。')
    focus = list(dict.fromkeys(topics))
    text = f'共 {len(files)} 份材料，定位 {len(refs)} 处。核对主题：' + '、'.join(focus) + '。'
    if unlocated:
        text += '未定位相关段落：' + '、'.join(unlocated) + '。'
    return result('success', text + '各文件单独定位，不认定违约事实。', refs, '逐文件条款定位', focus=focus)


def research(name, q, focus, pool):
    if name=='law':
        # ‘合同第四条’属于材料定位，不可被当成法条号。
        q = re.sub(r'(?:合同|协议)(?:的)?第'+NUM+r'条', '合同条款', q)
        lookup = exact(q,pool)
        if lookup is not None:
            refs, miss = lookup
            msg = f'按法名、条号及日期精确命中 {len(refs)} 条。'
            if miss:
                msg += '精确未命中：'+'、'.join(miss)+'。请核实法名、条号、日期与收录范围，不能据此认定条文不存在。'
            return result(('partial' if refs else 'no_evidence') if miss else 'success',msg,refs,'法名 + 条号 + 生效区间')
        if re.search('司法解释|劳动合同法|公司法|刑法|民事诉讼法|《(?!中华人民共和国民法典》|民法典》)',q):
            return result('no_evidence','样本库仅收录部分民法典条文，未收录所问法源。')
    # 有明确争点时不把整份合同的其他主题全塞进检索词。
    if concepts(q)[0] and focus:
        focus = [k for k in focus if k in ('延期交付','交付期限','违约金','不可抗力')]
    elif any(concepts(q)[:16]) and focus:
        focus = [k for k in focus if k in q]
    query = q + ' ' + ' '.join(focus)
    if name=='procedure':
        query = re.sub('起诉前','起诉',q)
        if re.search('材料', q):
            query += ' 起诉材料清单' if re.search('起诉|立案',q) else ' 开庭举证 证据交换' if re.search('举证|开庭|庭审',q) else ' 上诉材料' if re.search('上诉|二审',q) else ' 起诉材料清单'
    refs, trace = search(query,pool,8 if focus else 5)
    if name == 'case':
        for ref in refs:
            shared = [group.split()[0] for group,a,b in zip(GROUPS,concepts(query),concepts(ref['tags'])) if a and b]
            if shared:
                ref['note'] = '共同检索主题：' + '、'.join(shared) + '。' + ref['note']
    if not refs:
        return result('no_evidence','当前范围没有足够相关的资料。请补充具体争点、阶段或核对日期。',tool=trace)
    tip = {'law':'以下是相关候选，不是适用结论。请核对原文及时间条件。',
           'case':'仅为虚构对照案例。请区分当事人主张与模拟查明的事实，不预测胜诉概率。',
           'procedure':'以下为模拟所内清单。实际要求以案件阶段和受理机构通知为准。'}[name]
    return result('success',tip,refs,trace)


def make_run(q, user='演示律师', scope='public', injected_fail=None, material='',
             as_of='', label='本次材料', files=None):
    started = perf_counter()
    day = (date.fromisoformat(as_of) if as_of else date.today()).isoformat()
    if scope not in ('public','demo_case_a'):
        raise ValueError('请选择有效的演示范围')
    pool = docs()
    plan = classify(q, material or ('附加材料' if files else ''))
    tasks, results = [], {}
    explicit_law = ARTICLE.search(re.sub(r'(?:合同|协议)(?:的)?第'+NUM+r'条', '', q))
    for name in plan:
        # 独立查指定法条和起诉材料，不依赖合同事实。
        dep = 'contract' in plan and (name=='case' or (name=='law' and not explicit_law))
        tasks.append(dict(agent=name,dependency='contract' if dep else '',stage=2 if dep else 1))

    def execute(task):
        name = task['agent']
        if task['dependency'] and results['contract']['state'] != 'success':
            return result('blocked','未取得可核实的材料线索，未执行本次关联检索。')
        focus = results['contract']['focus'] if task['dependency'] else []
        if task['dependency'] and not focus:
            return result('blocked','材料中未识别到可传递的争点，请补充事实。')
        try:
            if injected_fail == name:
                raise RuntimeError('test')
            if name=='contract':
                if files:
                    bundle = ([dict(name=label, text=material)] if material.strip() else []) + files
                    return review_bundle(q, bundle)
                return review(q,material,label)
            return research(name,q,focus,visible(pool,name,scope,day))
        except TimeoutError:
            return result('failed','工具超时，未生成结果。')
        except Exception:
            return result('failed','该领域处理失败，请检查语料或重试。')

    def timed(task):
        start = perf_counter()
        output = execute(task)
        task['elapsed_ms'] = round((perf_counter() - start) * 1000, 2)
        return output

    with ThreadPoolExecutor(max_workers=4) as executor:
        for stage in (1,2):
            jobs = [(t,executor.submit(timed,t)) for t in tasks if t['stage']==stage]
            for task,job in jobs:
                name = task['agent']
                r = job.result()
                task['state'] = r['state']
                results[name] = dict(r,agent=name,name=NAMES[name])
    sources = [ref for r in results.values() for ref in r['evidence']]
    problems = [NAMES[t['agent']] for t in tasks if t['state']!='success']
    parts = []
    for name,r in results.items():
        refs = r['evidence']
        if not refs:
            continue
        if name == 'contract':
            requested = [x for x in refs if ' / ' in x['location'] and x['location'].split(' / ')[1] in q]
            important = [x for x in refs if '责任上限' in x['tags'] or '违约金' in x['tags']]
            if requested or (important and ('违约' in q or concepts(q)[0])):
                ref = (requested or important)[0]
                parts.append(f"材料 [{ref['id']}]：{ref['text'][:180]}" + ('…' if len(ref['text'])>180 else ''))
            else:
                parts.append(f'定位到 {len(refs)} 处相关材料')
        elif name == 'law':
            parts.append(('精确命中' if '条号' in r['tool'] else '候选依据') + '：《民法典》' + '、'.join(x['location'] for x in refs))
        else:
            parts.append(('虚构类案' if name=='case' else '流程清单') + '：' + '、'.join(x['title'] for x in refs))
    summary = '；'.join(x.rstrip('。') for x in parts)
    if problems:
        summary += ('。' if summary else '')+'未完整返回：'+'、'.join(problems)
    return dict(id=uuid4().hex[:12],principal=user,scope=scope,router=plan,tasks=tasks,
                results=results,sources=sources,summary=summary,as_of=day,
                elapsed_ms=round(1000*(perf_counter()-started),2))
