"""Research-only budget reservations; cumulative token counts are observed post-call."""
class ResearchBudget:
    def __init__(self, config, counts):
        self.counts=counts
        self.iterations=int(config['max_iterations'])
        self.tools=int(config['max_tool_calls'])
        self.total=int(config['max_total_tokens'])
        self.completion=int(config['max_completion_tokens'])
        if min(self.iterations,self.tools,self.total,self.completion)<1:
            raise ValueError('All research budgets must be positive')
        self.reserve_calls=min(2,self.iterations,self.tools)
        self.reserve_completion=min(int(config.get('report_reserved_tokens',4096)), max(1,self.completion//2))
        self.reserve_total=min(int(config.get('report_reserved_total_tokens',24000)),max(1,self.total//2))
        if min(self.reserve_completion,self.reserve_total)<1:
            raise ValueError('Report token reserves must be positive')

    def should_finalize(self):
        c=self.counts
        return (c['iterations']>=self.iterations-self.reserve_calls or c['tools']>=self.tools-self.reserve_calls
                or c['total']>=self.total-self.reserve_total or c['completion']>=self.completion-self.reserve_completion)

    def can_call(self):
        c=self.counts
        return c['iterations']<self.iterations and c['tools']<self.tools and c['total']<self.total and c['completion']<self.completion

    def remaining_tools(self, final=False):
        return max(0,self.tools-self.counts['tools']-(0 if final else self.reserve_calls))

    def count_response(self,response):
        for key,field in [('total','total_tokens'),('completion','completion_tokens')]:
            value=response.usage.get(field)
            if type(value) is not int or value<0:
                raise RuntimeError(f'Missing valid usage field: {field}')
            self.counts[key]+=value

    def status(self, *, final=False):
        """Snapshot before a model request (iterations already executed/started).

        Ratios use the research allowance, not the protected report reserve.
        Observed cumulative tokens are not a prediction of the next request.
        """
        limits = {'iterations': self.iterations, 'tools': self.tools,
                  'total': self.total, 'completion': self.completion}
        reserves = {'iterations': self.reserve_calls, 'tools': self.reserve_calls,
                    'total': self.reserve_total, 'completion': self.reserve_completion}
        remaining = {key: max(0, limit - self.counts[key]) for key, limit in limits.items()}
        research = {key: max(0, remaining[key] - reserves[key]) for key in limits}
        pressure = max(min(1.0, self.counts[key] / max(1, limits[key] - reserves[key]))
                       for key in limits)
        if final or self.should_finalize():
            pressure = 1.0
        urgency = ('critical' if pressure >= .9 else 'high' if pressure >= .75
                   else 'normal' if pressure >= .5 else 'low')
        return {'phase': 'report_only' if final else 'research',
                'urgency': urgency, 'pressure': round(pressure, 3),
                'remaining': remaining, 'research_remaining': research,
                'reserved_for_report': reserves}
