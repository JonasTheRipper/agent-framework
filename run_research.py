import argparse
import json
from pathlib import Path
import yaml
from agents.research_agent import ResearchAgent
from backends.qwen_backend import QwenBackend
from research.searxng_provider import SearXNGProvider
from research.webpage_reader import WebpageReader
from tools.research_tools import ResearchTools
from tools.tool_registry import ToolRegistry


def main():
    parser = argparse.ArgumentParser(description='Standalone research agent')
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--task-file', type=Path)
    group.add_argument('--query')
    parser.add_argument('--output', type=Path, help='Create a new JSON report at this path (never overwrite)')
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
        backend = QwenBackend(yaml.safe_load(f)['backends']['qwen'])
    session = ResearchTools(SearXNGProvider(config['search_port'], config['search_timeout'], config['max_results']),
        WebpageReader(config['allowed_hosts'], config['page_timeout'], config['max_page_chars']),
<<<<<<< Updated upstream
        config['max_searches'], config['max_fetches'])
    agent = ResearchAgent(backend, ToolRegistry(), config['agent'], session)
=======
        config['max_searches'], config['max_fetches'], config.get('max_document_reads', 24))
    agent_config = dict(config['agent'])
    agent_config['system_prompt'] += (
        '\nUse search_in_page for relevant passages beyond the initial preview, '
        'and read_page_section for precise context. Prefer original papers. '
        'Use exact identifiers from source URLs, not remembered or approximate IDs. '
        'Every substantive summary claim must also appear in a cited finding. '
        'Use complete sentences and check the final finding is not cut off. '
        'Do not infer that a retrieved page proves claims outside the excerpts read.'
    )
    agent = ResearchAgent(backend, ToolRegistry(), agent_config, session)
>>>>>>> Stashed changes
    try:
        report = agent.run_report(task)
    except (RuntimeError, KeyboardInterrupt) as e:
        print(f'\nResearch interrupted: {e}')
        return 1
    output = json.dumps(report.to_dict(), indent=2, ensure_ascii=False)
    print('\n=== Research Report ===\n' + output)
    if args.output:
        with args.output.open('x', encoding='utf-8') as f:
            f.write(output+'\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
