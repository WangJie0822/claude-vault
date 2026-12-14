"""合成质量守卫草案；校准前冻结，不含私人样本。"""
from pathlib import Path
import sys
import importlib.util
import json
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'skills' / 'vault-loader'))
from scripts._frontmatter_reader import Entry
from scripts._scorer import _kw_in_text

from scripts._recall_evidence import select_display_candidates, supplement_has_evidence, expand_short_identifiers

def decision(path, total=10):
    return SimpleNamespace(path=path, total=total)

def test_same_generic_word_across_fields_is_not_independent():
    e = Entry('notes/channel.md', tags=('配置',), summary='渠道配置说明', keywords=('配置',))
    a = [decision(e.path)]
    assert select_display_candidates(a, {e.path:e}, '设备配置', {'设备','配置'}) == []
    assert a[0].path == e.path

def test_title_identifier_beats_multi_field_generic_and_preserves_identity():
    weak = Entry('notes/driver.md', tags=('设备',), summary='设备操作', keywords=('设备',))
    good = Entry('notes/RavenDetector诊断.md', summary='逐路状态探针')
    a = [decision(weak.path,99), decision(good.path,5)]
    selected = select_display_candidates(a, {e.path:e for e in (weak,good)}, 'RavenDetector设备诊断', {'ravendetector','设备','诊断'})
    assert selected and selected[0] is a[1]
    assert len(a) == 2

def test_overlapping_bigrams_are_one_evidence_span():
    e = Entry('notes/unrelated.md', summary='处理方法')
    assert select_display_candidates([decision(e.path)],{e.path:e},'处理方法优化',{'处理','理方','方法','优化'}) == []


def test_context_phrase_defers_only_with_corroborating_candidate():
    from scripts._signal_collect import collect_signal_j_prompt_keywords

    weak = Entry('notes/日志.md', summary='精简子进程上下文')
    topic = Entry('notes/召回.md', keywords=('上下文',))
    other = Entry('notes/提问.md', summary='召回规则')
    entries = {entry.path: entry for entry in (weak, topic, other)}

    def rank(query, candidates):
        return [item.path for item in select_display_candidates(
            [decision(entry.path) for entry in candidates], entries, query,
            collect_signal_j_prompt_keywords(query))]

    query = '项目固定上下文和按提问召回有什么区别？'
    assert rank(query, [weak, topic, other])[-1] == weak.path
    # 缺少同时匹配上下文与其他主题的笔记时，保留已有短语排序。
    assert rank(query, [weak, other]) == [weak.path, other.path]
    assert rank('上下文', [weak, topic]) == [weak.path, topic.path]


def test_explicit_bare_cjk_topic_keeps_existing_relaxed_display():
    e = Entry('notes/crash.md', tags=('崩溃定位',), summary='空指针崩溃排查记录')
    assert select_display_candidates([decision(e.path)], {e.path: e}, '崩溃', {'崩溃'})
    generic = Entry('notes/channel.md', summary='设备配置说明')
    assert select_display_candidates([decision(generic.path)], {generic.path: generic}, '配置', {'配置'}) == []
    assert not supplement_has_evidence(e, '崩溃', {'崩溃'})  # 自动补充不继承单词展示放宽。

def test_summary_only_independent_business_evidence_without_keywords():
    e = Entry('notes/note.md',summary='证书轮换期间握手超时的排查记录')
    query='证书轮换导致握手超时'
    kws={'证书','轮换','握手','超时'}
    assert select_display_candidates([decision(e.path)],{e.path:e},query,kws)
    assert supplement_has_evidence(e,query,kws)

def test_tag_only_supplement_is_rejected():
    e=Entry('notes/force-mode.md',tags=('worktree',),summary='无人值守模式')
    assert not supplement_has_evidence(e,'清理worktree分支',{'清理','worktree','分支'})

def test_keyword_identifier_supplement_is_preserved():
    e=Entry('notes/clean.md',keywords=('submodule worktree',),summary='聚合判定说明')
    assert supplement_has_evidence(e,'清理worktree分支',{'清理','worktree','分支'})

def test_single_generic_summary_word_is_rejected():
    e=Entry('notes/other.md',summary='提交后记录状态')
    assert not supplement_has_evidence(e,'提交截图结果',{'提交','截图','结果'})

def test_short_identifier_is_exact_and_corpus_bounded():
    es={'n.md':Entry('n.md',tags=('ssh','bug'),summary='TLS握手说明')}
    assert expand_short_identifiers('ssh TLS bug wj xssh',es) == {'ssh','tls'}
    assert expand_short_identifiers('assh sshd',es) == set()


def test_digit_prefixed_identifiers_cannot_create_new_evidence():
    for query, name in [('123ssh', 'SSH'), ('3tls', 'TLS')]:
        e = Entry('notes/%s.md' % name, keywords=(name,))
        entries = {e.path: e}
        assert expand_short_identifiers(query, entries) == set()
        assert select_display_candidates([decision(e.path)], entries, query, set()) == []
        assert not supplement_has_evidence(e, query, set())
    e = Entry('notes/SSH.md', keywords=('ssh',))
    assert expand_short_identifiers('ssh故障', {e.path: e}) == {'ssh'}


def test_short_identifier_restore_respects_existing_prompt_window():
    from scripts._signal_collect import MAX_PROMPT_BYTES, collect_signal_j_prompt_keywords
    e = Entry('notes/SSH.md', keywords=('ssh',))
    query = ' ' * MAX_PROMPT_BYTES + 'ssh'
    assert collect_signal_j_prompt_keywords(query) == set()
    assert expand_short_identifiers(query, {e.path: e}) == set()
    assert not supplement_has_evidence(e, query, set())


def test_evidence_consumes_budgeted_upstream_keywords_without_readding_short_ids():
    from scripts._signal_collect import collect_signal_j_prompt_keywords
    e = Entry('notes/SSH.md', keywords=('ssh',))
    query = 'quasar ssh cinder'
    keywords = collect_signal_j_prompt_keywords(query, max_keywords=1,
        extra_identifiers=expand_short_identifiers(query, {e.path: e}))
    assert keywords == {'quasar'}
    assert select_display_candidates([decision(e.path)], {e.path: e}, query, keywords) == []


def test_supplement_does_not_restore_identifiers_dropped_by_upstream_budget():
    from scripts._signal_collect import collect_signal_j_prompt_keywords
    e = Entry('notes/SSH.md', keywords=('ssh',))
    query = 'quasar ssh cinder'
    keywords = collect_signal_j_prompt_keywords(query, max_keywords=1,
        extra_identifiers=expand_short_identifiers(query, {e.path: e}))
    assert keywords == {'quasar'}
    assert not supplement_has_evidence(e, query, keywords)


def test_empty_admitted_does_not_prepare_display_corpus(monkeypatch):
    from scripts import _recall_evidence
    e = Entry('notes/bridge.md', keywords=('bridge',))
    calls = []
    real = _recall_evidence._fields
    def measured(entry):
        calls.append(entry.path)
        return real(entry)
    monkeypatch.setattr(_recall_evidence, '_fields', measured)
    assert select_display_candidates([], {e.path: e}, 'bridge transport', {'bridge', 'transport'}) == []
    assert calls == []

def test_parent_directory_cannot_be_business_evidence():
    e=Entry('RavenDetector/archive.md',summary='流程说明')
    assert select_display_candidates([decision(e.path)],{e.path:e},'RavenDetector',{'ravendetector'}) == []

def test_topic_alone_cannot_admit_or_supplement():
    e=Entry('notes/WidgetProtocol.md',summary='组件说明')
    assert select_display_candidates([decision(e.path)],{e.path:e},'仅做优化',{'优化'},('widgetprotocol',)) == []

def test_identifier_boundary_does_not_accept_substrings():
    e=Entry('notes/mega-release.md',summary='配置说明')
    assert not supplement_has_evidence(e,'release',{'release'})

def test_frozen_independent_holdout():
    rows=json.loads((Path(__file__).with_name('fixtures') / 'recall_evidence_holdout.json').read_text(encoding='utf-8'))
    for row in rows:
        e=Entry(**row['entry']); es={e.path:e}; kws=set(row['keywords'])
        assert bool(select_display_candidates([decision(e.path)],es,row['query'],kws)) is row['display'],row['id']
        assert supplement_has_evidence(e,row['query'],kws) is row['supplement'],row['id']

def test_query_frequency_covers_keywords_summary_and_tags():
    rare=Entry('notes/quasar.md',keywords=('quasar',))
    common=Entry('notes/alpha.md',keywords=('alpha',))
    fillers=[Entry('notes/f%d.md'%i,**{field:('alpha',) if field in ('tags','keywords') else 'alpha'})
             for i,field in enumerate(('tags','summary','keywords'))]
    es={e.path:e for e in [rare,common]+fillers}
    a=[decision(common.path,99),decision(rare.path,1)]
    assert select_display_candidates(a,es,'alpha quasar',{'alpha','quasar'})[0] is a[1]

def test_same_term_three_fields_does_not_beat_title_evidence():
    a=Entry('notes/Orion.md',summary='流程说明')
    b=Entry('notes/Orion-b.md',tags=('orion',),summary='orion',keywords=('orion',))
    items=[decision(a.path),decision(b.path,99)]
    assert select_display_candidates(items,{e.path:e for e in (a,b)},'orion',{'orion'})[0] is items[0]

def test_complete_identifier_beats_accumulated_fragments():
    exact=Entry('notes/QuasarFaultEngine.md')
    fragments=Entry('notes/证书轮换握手超时.md')
    items=[decision(fragments.path),decision(exact.path)]
    kws={'quasarfaultengine','证书','轮换','握手','超时'}
    result=select_display_candidates(items,{e.path:e for e in (exact,fragments)},
                                     'QuasarFaultEngine证书轮换握手超时',kws)
    assert result[0] is items[1]

def test_cross_word_bigram_in_title_is_not_a_strong_anchor():
    e=Entry('notes/琉理隐蔽.md',summary='词面巧合')
    assert not select_display_candidates([decision(e.path)],{e.path:e},'处理隐私',{'处理','理隐','隐私'})

def test_generic_topic_word_can_support_real_title_business_word():
    e=Entry('notes/评审中断恢复.md',summary='会话中断后的状态记录')
    assert select_display_candidates([decision(e.path)],{e.path:e},'会话评审中断',{'会话','评审','中断'})

def test_explicit_skill_and_superpowers_topics_are_not_generic_actions():
    es={e.path:e for e in (Entry('notes/Skill触发.md'),Entry('notes/superpowers流程.md'))}
    items=[decision(p) for p in es]
    assert len(select_display_candidates(items,es,'skill和superpowers有什么关系',{'skill','superpowers'})) == 2

def test_overlapping_bigram_bridge_counts_as_one_summary_chain():
    from scripts._recall_evidence import _independent_terms
    e=Entry('notes/memo.md',summary='青铜齿轮')
    assert len(_independent_terms({'青铜','铜齿','齿轮'},'青铜齿轮')) == 1

def test_controller_cross_word_title_example_is_rejected():
    e=Entry('notes/音怎开关.md')
    assert not select_display_candidates([decision(e.path)],{e.path:e},'语音怎么配置',{'语音','音怎','怎么','配置'})
    assert not supplement_has_evidence(e,'语音怎么配置',{'语音','音怎','怎么','配置'})

def test_summary_fallback_from_actual_upstream_extractor():
    from scripts._signal_collect import collect_signal_j_prompt_keywords
    e=Entry('notes/memo.md',summary='证书过期会使 TLS 握手超时')
    query='证书过期导致 TLS 握手超时'
    keywords=collect_signal_j_prompt_keywords(query)
    assert supplement_has_evidence(e,query,keywords)

def test_contiguous_business_summary_phrase_is_one_strong_chain():
    from scripts._signal_collect import collect_signal_j_prompt_keywords
    e=Entry('notes/memo.md',summary='缓存版本契约与降级规则')
    query='缓存版本契约怎么设计'
    assert select_display_candidates([decision(e.path)],{e.path:e},query,collect_signal_j_prompt_keywords(query))
    assert supplement_has_evidence(e,query,collect_signal_j_prompt_keywords(query))

def test_full_technical_tag_requires_second_current_context_for_display():
    e=Entry('notes/memo.md',tags=('mangle',),summary='路径转换的规避')
    query='Windows路径mangle问题'
    assert select_display_candidates([decision(e.path)],{e.path:e},query,{'windows','路径','mangle'})
    assert not supplement_has_evidence(e,query,{'windows','路径','mangle'})
