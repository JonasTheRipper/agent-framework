"""Find the most recent successful review for the exact project/workspaces."""
from .supervisor import independent_test_digest
from .workspace_manager import WorkspaceSnapshot


def latest_review_seed(checkpoints, manager, project):
    candidates = []
    for directory in checkpoints.root.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            continue
        state = checkpoints.load(directory.name)
        settings = state['settings']
        if (state['phase'] == 'finished' and state.get('status') == 'passed'
                and settings.get('project') == project
                and settings.get('developer_workspace') == str(manager.developer_workspace)
                and settings.get('testing_workspace') == str(manager.testing_workspace)
                and state.get('review_seed') is not None and state.get('rounds')):
            candidates.append(state)
    if not candidates:
        return None
    state = max(candidates, key=lambda x: (x['updated_at'], x['run_id']))
    last = state['rounds'][-1]
    name = last['snapshot']
    path = manager._project_directory(manager.testing_workspace, name)
    digest = independent_test_digest(WorkspaceSnapshot(project, name, path))
    events = [e for e in state.get('git_events', [])
              if e.get('event') == 'review' and e.get('snapshot') == name]
    if events and events[-1].get('test_digest') != digest:
        raise ValueError('Last successful review test file changed; choose an explicit seed.')
    return name
