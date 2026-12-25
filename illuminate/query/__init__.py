"""Dashboard queries. Each tab loads only what it shows.

params.py reads the request, scope.py says what it covers, samples.py, power.py, requests.py and compare.py read
the data, tabs.py builds each tab and raw.py answers the plain data routes.

Chart data are fixed-width time buckets (about 700 per range). Each chart series is a list
of [ts, mean, min, max] points with `None` where the line must break (a time gap, or a
bucket where the source reported but this metric was missing or filtered out).
"""
from .params import BadRequest
from .raw import answer, export_csv
from .tabs import dashboard, now_view

__all__ = ['BadRequest', 'answer', 'dashboard', 'export_csv', 'now_view']
