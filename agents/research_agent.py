import json
from .tool_agent import ToolAgent
from reports.research_report import ResearchFinding, ResearchReport
from tools.research_tools import create_research_tools, create_research_report_tool


class ResearchAgent(ToolAgent):
    def __init__(self, backend, tool_registry, config, research_tools):
        if tool_registry.get_schemas():
            raise ValueError("ResearchAgent requires a dedicated empty ToolRegistry")
        super().__init__(backend=backend, tool_registry=tool_registry, config=config)
        self.research_tools = research_tools
        self._submission = None
        self._question = ''
        for tool in create_research_tools(research_tools):
            self.tool_registry.register(tool)
        self.tool_registry.register(create_research_report_tool(self._submit_report))

    def _submit_report(self, summary, findings, limitations):
        if self._submission is not None:
            return {'error': 'Report already submitted'}
        ids = list(dict.fromkeys(sid for finding in findings for sid in finding['source_ids']))
        if any(sid not in self.research_tools.sources for sid in ids):
            return {'error': 'Unknown source ID in findings'}
        if not findings and not limitations:
            return {'error': 'Empty findings require an explicit limitation'}
        records = []
        for finding in findings:
            refs = tuple(finding['source_ids'])
            confidence = finding['confidence']
            if confidence == 'high' and not any(
                self._has_read_evidence(self.research_tools.sources[sid]) for sid in refs
            ):
                return {'error': 'High confidence requires a retrieved webpage or an actually read PDF passage; downgrade unsupported claims'}
            records.append(ResearchFinding(finding['claim'], refs, confidence))
        self._submission = ResearchReport(self._question, summary, tuple(records),
            tuple(self.research_tools.sources[sid] for sid in ids), tuple(limitations))
        return {'accepted': True}

    @staticmethod
    def _has_read_evidence(source):
        if source.access == 'page':
            return True
        if source.access == 'pdf':
            return any(section.page is not None for section in source.sections)
        return False

    def run_report(self, task):
        self.research_tools.reset()
        self._submission = None
        self._question = task
        super().run(task)
        batches = [m['tool_calls'] for m in self.messages if m['role']=='assistant' and m.get('tool_calls')]
        if self._submission is None or not batches or len(batches[-1]) != 1:
            raise RuntimeError('No valid separate final research report')
        call = batches[-1][0]
        if call['function']['name'] != 'submit_research_report':
            raise RuntimeError('Report must be the final tool call')
        results = [m for m in self.messages if m['role']=='tool' and m.get('tool_call_id') == call['id']]
        if len(results) != 1 or json.loads(results[0]['content']).get('accepted') is not True:
            raise RuntimeError('Final report was not accepted')
        return self._submission
