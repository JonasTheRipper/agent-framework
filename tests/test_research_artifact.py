import pytest
from orchestration.research_artifact import render_report, install_artifact, TaskStateError


def report():
    return {'summary':'KEY FINDINGS: '+ 'A'*1800+'\n\nDESIGN DECISIONS (proposed): use per-machine permutations; tie-break by job index; reject cycles; track incumbent.\n\nLIMITATIONS: not verified.',
            'findings':[{'claim':f'Claim {i}', 'source_ids':[f'S{i}'], 'confidence':'medium'} for i in range(12)],
            'sources':[{'source_id':f'S{i}', 'title':f'Title {i}', 'url':f'https://example.org/{i}', 'access':'snippet','excerpt':'X'*40000} for i in range(12)],
            'limitations':['Full text unavailable.']}


def test_render_preserves_all_decisions_and_sources():
    out=render_report(report())
    assert '### Design decisions (proposed)' in out
    assert 'tie-break by job index; reject cycles; track incumbent.' in out
    assert 'A'*1800 in out and 'Claim 11' in out and 'S11: Title 11' in out
    assert 'Full text unavailable.' in out and 'X'*100 not in out


def test_no_invented_design_section():
    r=report();r['summary']='Only evidence.'
    assert '### Design decisions' not in render_report(r)


def test_limit_fails_instead_of_truncating():
    r=report();r['summary']='A'*33000
    with pytest.raises(TaskStateError,match='exceeds'): render_report(r)


def test_unknown_source():
    r=report();r['findings'][0]['source_ids']=['missing']
    with pytest.raises(TaskStateError,match='Unknown source'):render_report(r)


def test_create_idempotent(tmp_path):
    p=tmp_path/'research.md';b=tmp_path/'backup'
    assert install_artifact(p,'new','old',b)=='created'
    assert install_artifact(p,'new','old',b)=='unchanged'
    assert p.read_text()=='new' and not b.exists()


def test_migrate_exact_old(tmp_path):
    p=tmp_path/'research.md';b=tmp_path/'backup';p.write_text('old')
    assert install_artifact(p,'new','old',b)=='migrated'
    assert p.read_text()=='new' and b.read_text()=='old'


def test_preserve_manual_edits(tmp_path):
    p=tmp_path/'research.md';b=tmp_path/'backup';p.write_text('manual')
    with pytest.raises(TaskStateError,match='differs'):install_artifact(p,'new','old',b)
    assert p.read_text()=='manual' and not b.exists()


def test_reject_symlink(tmp_path):
    p=tmp_path/'research.md';target=tmp_path/'target';target.write_text('old');p.symlink_to(target)
    with pytest.raises(OSError):install_artifact(p,'new','old',tmp_path/'backup')
    assert target.read_text()=='old'


def test_reject_hardlink(tmp_path):
    import os
    p=tmp_path/'research.md';target=tmp_path/'target';target.write_text('old');os.link(target,p)
    with pytest.raises(TaskStateError):install_artifact(p,'new','old',tmp_path/'backup')
    assert target.read_text()=='old'
