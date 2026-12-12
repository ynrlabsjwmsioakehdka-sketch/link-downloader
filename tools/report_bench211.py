"""Summarize the three alternating benchmark pairs without discarding slow trials."""
import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]


def record(data):
    ui = data['ui']
    rate = [s[1] for s in ui['scroll']]
    tail = [s[2] for s in ui['scroll']]
    extra = ui['reader_peak_mib'] - ui['before_reader_mib']
    freed = ui['reader_peak_mib'] - ui['reader_closed_mib']
    return {
        'startup_ms': ui['first_paint_ms'],
        'idle_mib': ui['idle_mib'],
        'peak_mib': ui['peak_mib'],
        'scroll_median': round(median(rate), 2),
        'scroll_min': min(rate),
        'scroll_worst_p95_ms': max(tail),
        'article_first_ms': ui['reader_first_ms'],
        'article_ready_ms': ui['reader_complete_ms'],
        'reader_peak_mib': ui['reader_peak_mib'],
        'reader_closed_mib': ui['reader_closed_mib'],
        'reader_added_mib': round(extra, 1),
        'reader_freed_mib': round(freed, 1),
        'reader_recovery_pct': round(freed / extra * 100, 1) if extra > 0 else None,
        'frame_ms': ui['decode_ms'],
        'seek_ms': ui['seek_ms'],
        'cpu_pct': data['network']['cpu_pct_one_core'],
        'wall_s': data['network']['wall_s'],
        'cpu_s': round(data['network']['cpu_pct_one_core'] * data['network']['wall_s'] / 100, 3),
    }


def summarize(folder):
    result = {}
    for target, names in [('base', ['baseline211', 'pair2b', 'pair3b']),
                          ('initial', ['after211', 'pair2a', 'pair3a']),
                          ('final', ['final211b', 'final211c', 'final211d'])]:
        rows = []
        for name in names:
            raw = json.loads((folder / f'{name}.json').read_text('utf-8'))
            assert raw['ui']['reader_items'] == 155 and raw['network']['verified_mib'] == 72
            assert [s[0] for s in raw['ui']['scroll']] == [0, 6, 12]*2
            rows.append(record(raw))
        result[target] = rows
    for metric in result['base'][0]:
        line = []
        for group in result.values():
            values = [r[metric] for r in group]
            valid = [value for value in values if value is not None]
            line.append((values, median(valid) if valid else None))
        print(metric, *line)


if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder', nargs='?', type=Path, default=ROOT / 'build')
    summarize(p.parse_args().folder)
