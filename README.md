# daily.

A to-do list with statistics that runs as a desktop app.
Logic and storage are in Python, the interface is HTML/CSS/JS shown in its own window.

Built with the help of Claude (AI-assisted development).

## Features

- **Day** — add tasks, mark them done, progress ring (e.g. “75% · 3 of 4”), switch days with ← →
- **History** — past days with completion rate; move unfinished tasks to today
- **Month** — done / not done stats and an activity calendar
- **Year** — yearly summary with a bar for each month
- **Summaries** — on the first day of a new month a summary of the previous one appears
- Dark minimal design

## Tech stack

Python 3 · SQLite · HTML/CSS/JavaScript · pywebview · PyInstaller

## How to run

```bash
pip install pywebview
python daily.py
```

Run in a browser tab instead of a window: `python daily.py --browser`

## Build a standalone app

```bash
python build.py
```

- Windows: `dist\daily.exe`
- macOS: `daily.app`

Tasks are stored in the user data folder (`%APPDATA%\daily` on Windows,
`~/Library/Application Support/daily` on macOS), not in the project folder.
