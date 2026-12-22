"""本地工具层：结构化定位、概念余弦 + BM25、RRF 与规则精排。"""
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path
import json
import math
import re

DATA = Path(__file__).resolve().parent / 'data'
TOP, FUSED, K = 50, 30, 60


def docs():
    """Load and validate the demonstration corpus before it enters retrieval."""
    path = DATA / 'corpus.json'
    rows = json.loads(path.read_text('utf-8-sig'))
    if not isinstance(rows, list) or not rows:
        raise ValueError('corpus.json: 顶层必须是非空列表')
    required = {'id','domain','title','location','scope','source','text','tags','note','version'}
    domains = {'law','case','procedure'}
    scopes = {'public','demo_case_a'}
    ids = set()
    for index, row in enumerate(rows, 1):
        where = f'corpus.json 第 {index} 条'
        if not isinstance(row, dict):
            raise ValueError(f'{where}: 每条记录必须是对象')
        missing = required - row.keys()
        if missing:
            raise ValueError(f'{where}: 缺少字段 {", ".join(sorted(missing))}')
        for key in required:
            if not isinstance(row[key], str):
                raise ValueError(f'{where}: 字段 {key} 必须是字符串')
        if not all(row[k].strip() for k in ('id','domain','title','location','scope','source','text')):
            raise ValueError(f'{where}: id/domain/title/location/scope/source/text 不能为空')
        if row['id'] in ids:
            raise ValueError(f'{where}: id 重复：{row["id"]}')
        ids.add(row['id'])
        if row['domain'] not in domains:
            raise ValueError(f'{where}: 未知领域 {row["domain"]}')
        if row['scope'] not in scopes:
            raise ValueError(f'{where}: 未知资料范围 {row["scope"]}')
        for key in ('since','until'):
            if key in row:
                try:
                    parsed = date.fromisoformat(row[key])
                except (TypeError, ValueError):
                    raise ValueError(f'{where}: {key} 必须使用 YYYY-MM-DD') from None
                if parsed.isoformat() != row[key]:
                    raise ValueError(f'{where}: {key} 必须使用 YYYY-MM-DD')
        if 'since' in row and 'until' in row and row['since'] >= row['until']:
            raise ValueError(f'{where}: since 必须早于 until')
        if row['domain'] == 'law':
            if not row.get('since'):
                raise ValueError(f'{where}: 法条缺少生效日期 since')
            if type(row.get('article')) is not int or row['article'] < 1:
                raise ValueError(f'{where}: 法条记录需要正整数 article')
            if not isinstance(row.get('url'), str) or not re.fullmatch(r'https://[A-Za-z0-9.-]+/[^\s]*', row['url']):
                raise ValueError(f'{where}: 法条记录需要 HTTPS 来源 url')
    return rows


def visible(rows, domain, scope, day):
    # 先过滤再打分。until 为首个失效日。
    return [r for r in rows if r['domain'] == domain and r['scope'] in ('public', scope)
            and r.get('since', '0001-01-01') <= day < r.get('until', '9999-12-31')]


NUM = r'[零〇一二三四五六七八九十百千两\d]+'
ARTICLE = re.compile(r'第?\s*(' + NUM + r')\s*条(?!款)')


def number(s):
    if s.isdecimal():
        return int(s) if len(s) < 8 else -1
    digits = '零一二三四五六七八九'
    s = s.replace('〇', '零').replace('两', '二')
    if all(c in digits for c in s):
        return int(''.join(str(digits.index(c)) for c in s)) if len(s) < 8 else -1
    value = current = 0
    for c in s:
        if c in digits:
            current = digits.index(c)
        elif c in '十百千':
            value += (current or 1) * {'十':10, '百':100, '千':1000}[c]
            current = 0
        else:
            return -1
    return value + current


# 每一个维度代表一个可解释的法律检索概念，并非神经网络嵌入。
GROUPS = [
    '延期交付 延期交货 逾期交货 交货逾期 逾期交付 晚交 迟交 晚到 迟延交付 迟延交货 延迟交货 没按时交货 交货晚 交付期限 交货时间 交货延期 延迟交付 交货迟了',
    '违约责任 违反合同 不履行合同 违反约定 继续履行 违约了 违约怎么办',
    '违约金 滞纳金 违约罚金 迟延履行', '违约金过高 违约金太高 违约金过多 调低违约金 减少违约金',
    '解除合同 解除权 解约 合同解除 催告', '损失赔偿 赔偿损失 可得利益 损失 赔偿',
    '不可抗力 免责 天灾 自然灾害', '拖欠货款 逾期付款 不付钱 不给钱 拖欠尾款 欠款 迟延付款 拖欠款项 不付款',
    '诉讼时效 时效', '减损义务 扩大损失 减损', '起诉 立案 诉前 诉讼流程 起诉状 材料清单',
    '开庭 庭审 质证 举证 证据交换', '二审 上诉', '交接表 交接清单', '验收 签收',
    '支付价款 付款 货款 尾款', '买卖合同 采购合同 购销合同', '责任上限 封顶 最高限额 不超过',
]
ALIASES = [g.split() for g in GROUPS]


def concepts(text):
    return [int(any(term in text for term in words)) for words in ALIASES]


def terms(text):
    text = re.sub(r'中华人民共和国|民法典|法律规定|有关规定|诉讼材料|类似案例|相关案例|法律法规|司法解释|规定|合同|案例|法规|请问|如何|哪些|法律|查询|什么|需要|相关|问题|材料|是否|分析|条款|责任的', ' ', text)
    return Counter(w[i:i+2] for w in re.findall('[㐀-鿿]+', text) for i in range(len(w)-1))


def rrf(rankings):
    total = defaultdict(float)
    for ids in rankings:
        for rank, key in enumerate(ids[:TOP], 1):
            total[key] += 1 / (K + rank)
    return dict(sorted(total.items(), key=lambda pair: -pair[1])[:FUSED])


def document_frequencies(bags):
    """Return the number of documents containing each term, not term frequency."""
    return Counter(word for bag in bags.values() for word in bag.keys())


def search(query, rows, limit=5):
    """输入必须是已按域、范围和时间过滤的文档。"""
    by_id = {d['id']: d for d in rows}
    q, vector = terms(query), concepts(query)
    texts = {i:' '.join([d['title'], d['tags'], d['text']]) for i,d in by_id.items()}
    bags = {i:terms(t) for i,t in texts.items()}
    df = document_frequencies(bags)
    avg = sum(sum(b.values()) for b in bags.values()) / max(1,len(bags)) or 1
    dense, sparse, boost = {}, {}, {}
    for i, bag in bags.items():
        tags = by_id[i]['tags']
        v = concepts(tags + ' ' + by_id[i]['title'])
        overlap = sum(a*b for a,b in zip(vector,v))
        if overlap:
            dense[i] = overlap / math.sqrt(sum(vector)*sum(v))
        bm = sum(math.log(1+(len(rows)-df[w]+.5)/(df[w]+.5)) * bag[w]*2.2 /
                 (bag[w]+1.2*(.25+.75*sum(bag.values())/avg)) for w in q.keys() & bag.keys())
        if bm:
            sparse[i] = bm
        boost[i] = sum(len(tag) for tag in tags.split() if tag in query and tag not in ('期限','起算','调整','流程','诉讼'))
    ranks = [sorted(scores, key=scores.get, reverse=True)[:TOP] for scores in (dense,sparse)]
    fused = rrf(ranks)
    def score(i):
        return 20*fused[i] + dense.get(i,0) + .15*boost[i] + .08*sparse.get(i,0)
    order = sorted(fused, key=score, reverse=True)
    # 有明确概念时不按偶然出现的通用字词补足 Top-K。
    selected = [i for i in order if i in dense or boost[i] or
                (not dense and len(q.keys() & bags[i].keys()) >= 2)]
    # If an explicit article number was supplied, do not pad exact results with adjacent provisions.
    requested_articles = {number(m.group(1)) for m in ARTICLE.finditer(query)}
    explicitly_named = bool(re.search(r'《[^》]*(?:法|典|条例|规定|解释|协议)[^》]*》|(?:中华人民共和国)?民法典|法条',query))
    if any(d.get('domain') == 'law' for d in rows) and requested_articles and explicitly_named and not re.search(r'相关法|相邻条|类似规定|配套条款',query):
        selected = [i for i in selected if by_id[i].get('article') in requested_articles]
    trace = f'概念余弦 {len(ranks[0])} / BM25 {len(ranks[1])} / RRF {len(fused)} / 精排保留 {len(selected[:limit])}'
    return [dict(by_id[i], rrf=round(fused[i], 6), ranking={
        'bm25': round(sparse.get(i, 0), 4), 'concept': round(dense.get(i, 0), 4),
        'tag_chars': boost[i], 'score': round(score(i), 4),
    }) for i in selected[:limit]], trace


def exact(question, laws):
    """未能确认法名、指定但缺失的条号均不交给模糊检索冒充。"""
    matches = list(ARTICLE.finditer(question))
    if not matches:
        return None
    found, missing = {}, []
    title, last = '', 0
    for match in matches:
        before = question[last:match.start()].strip()
        named = re.search(r'《([^》]+)》\s*(?:的)?$|((?:中华人民共和国)?民法典)\s*(?:的)?$', before)
        if named:
            title = named.group(1) or named.group(2)
        elif re.search(r'法|条例|解释|合同|协议', before):
            title = ''
        last = match.end()
        n = number(match.group(1))
        hit = [d for d in laws if title in ('民法典','中华人民共和国民法典') and
               d['title']=='《中华人民共和国民法典》' and d['article']==n]
        if len(hit)==1 and not re.match(r'之[一二三四五六七八九十\d]',question[last:]):
            found[hit[0]['id']] = hit[0]
        else:
            missing.append(match.group().strip())
    return list(found.values()), missing
