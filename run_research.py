import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import yaml
from agents.research_agent import ResearchAgent
from backends.qwen_backend import QwenBackend
from observability.instrumentation import ObservedBackend, ObservedToolRegistry
from observability.run_logger import RunLogger
from research.searxng_provider import SearXNGProvider
from research.webpage_reader import WebpageReader
from tools.research_tools import ResearchTools
from tools.tool_registry import ToolRegistry


def create_research_run_dir(runs_dir: Path) -> tuple[str, Path]:
    runs_root = Path(runs_dir).resolve()
    runs_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    now = datetime.now(timezone.utc)
    run_id = f"{now:%Y%m%dT%H%M%S}_{uuid4().hex[:12]}"
    run_dir = runs_root / run_id
    run_dir.mkdir(mode=0o700)
    return run_id, run_dir


def main():
    parser = argparse.ArgumentParser(description='Standalone research agent')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--task-file', type=Path)
    group.add_argument('--query')
    parser.add_argument('--output', type=Path, help='Create a new JSON report at this path (never overwrite)')
    parser.add_argument('--runs-dir', type=Path, default=Path('runs'),
                        help='Directory for research run metrics and events (default: runs)')
    args = parser.parse_args()
    try:
        task = (args.task_file.read_text(encoding='utf-8') if args.task_file else args.query).strip()
    except (OSError, UnicodeError) as e:
        parser.error(str(e))
    if not task:
        parser.error('Task must not be empty')
    if args.output and args.output.exists():
        parser.error('Output already exists')
    root = Path(__file__).resolve().parent
    with (root/'config/research.yaml').open(encoding='utf-8') as f:
        config = yaml.safe_load(f)['research']
    with (root/'config/backends.yaml').open(encoding='utf-8') as f:
        raw_backend = QwenBackend(yaml.safe_load(f)['backends']['qwen'])
    run_id, run_dir = create_research_run_dir(args.runs_dir)
    logger = RunLogger()
    logger.bind(run_dir, phase='research_running')
    backend = ObservedBackend(raw_backend, logger)
    registry = ObservedToolRegistry(ToolRegistry(), logger)
    session = ResearchTools(SearXNGProvider(config['search_port'], config['search_timeout'], config['max_results']),
        WebpageReader(config['allowed_hosts'], config['page_timeout'], config['max_page_chars']),
        config['max_searches'], config['max_fetches'])
    agent = ResearchAgent(backend, registry, config['agent'], session)
    print(f'Run ID: {run_id}', flush=True)
    try:
        report = agent.run_report(task)
    except (RuntimeError, KeyboardInterrupt) as e:
        logger.emit('checkpoint', phase='paused', status='interrupted')
        logger.close()
        print(f'\nResearch interrupted: {e}')
        return 1
    output = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    (run_dir / 'research_report.json').write_text(output + '\n', encoding='utf-8')
    logger.emit('checkpoint', phase='finished', status='passed')
    logger.close()
    print('\n=== Research Report ===\n' + output)
    if args.output:
        with args.output.open('x', encoding='utf-8') as f:
            f.write(output+'\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
