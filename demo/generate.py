
"""Create synthetic inputs for the offline demonstration on 17 October 2026."""
import argparse
import csv
from datetime import date, timedelta
import json
from pathlib import Path
from random import Random

TEAMS = (
    'Arsenal', 'Aston Villa', 'Brentford', 'Brighton', 'Burnley', 'Chelsea',
    'Crystal Palace', 'Everton', 'Fulham', 'Leeds', 'Liverpool', 'Man City',
    'Man United', 'Newcastle', 'Norwich', 'Southampton', 'Tottenham', 'Watford',
    'West Ham', 'Wolves',
)
AS_OF = date(2026, 10, 17)
FIELDS = ('Div', 'Date', 'Time', 'HomeTeam', 'AwayTeam')
RESULT = ('FTHG', 'FTAG', 'FTR')


def round_robin(teams):
    line = list(teams)
    rounds = []
    for i in range(len(teams) - 1):
        pairs = list(zip(line[:len(line)//2], reversed(line[len(line)//2:])))
        rounds.append([(b, a) if (i + j) % 2 else (a, b)
                       for j, (a, b) in enumerate(pairs)])
        line[1:] = [line[-1], *line[1:-1]]
    return rounds + [[(b, a) for a, b in games] for games in rounds]


def save_csv(file, headers, rows):
    with file.open('w', encoding='utf-8', newline='') as fh:
        writer = csv.writer(fh)
        writer.writerow(headers)
        writer.writerows(rows)


def generate(output):
    football = output / 'football_data'
    football.mkdir(parents=True, exist_ok=True)
    future = []
    for start_year in range(2021, 2027):
        start = date(start_year, 8, 8)
        start += timedelta(days=(5 - start.weekday()) % 7)
        rng = Random(start_year)
        teams = list(TEAMS)
        rng.shuffle(teams)
        rows = []
        for week, pairs in enumerate(round_robin(teams)):
            for slot, (home, away) in enumerate(pairs):
                d = start + timedelta(days=7 * week + slot // 6)
                row = ('E0', d.strftime('%d/%m/%Y'), ['12:30', '15:00', '17:30'][slot % 3], home, away)
                if d < AS_OF:
                    hg, ag = rng.randrange(5), rng.randrange(4)
                    rows.append((*row, hg, ag, 'H' if hg > ag else 'A' if hg < ag else 'D'))
                elif d < AS_OF + timedelta(days=7):
                    future.append(row)
        season = f'{start_year % 100:02}{(start_year + 1) % 100:02}'
        save_csv(football / f'E0_{season}.csv', (*FIELDS, *RESULT), rows)
    save_csv(football / 'fixtures.csv', FIELDS, future)
    holidays = [{"date": date(y, month, day).isoformat(), "title": "Synthetic calendar flag"}
                for y in range(2021, 2027) for month, day in ((1, 1), (5, 1), (12, 26))]
    with (output / 'bank-holidays.json').open('w', encoding='utf-8') as fh:
        json.dump({"england-and-wales": {"events": holidays}}, fh, indent=2)
        fh.write('\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parent)
    generate(parser.parse_args().output)
