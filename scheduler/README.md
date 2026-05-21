# Windows Task Scheduler — Investment System Automation

Three XML task definitions that wire `fetch.py` and `briefing.py` to the
Windows Task Scheduler so the pipeline runs without manual invocation.

## Tasks

| File | Schedule | What it runs |
|---|---|---|
| `hourly_rss.xml`     | every hour, 24/7         | `python fetch.py --group hourly` |
| `daily_briefing.xml` | every day at 07:00 local | `python fetch.py --group daily` then `python briefing.py --no-fetch` |
| `weekly_research.xml`| Sundays at 09:00 local   | `python fetch.py --group weekly` |

All three:
- Skip on battery power
- Run only when network is available
- Allow on-demand triggering (`schtasks /Run`)
- Have execution-time limits (30 min / 1 hr / 2 hr respectively)
- Use the project root as the working directory

## Before registering: substitute the project path

Each XML contains the placeholder `__PROJECT_PATH__` for the working
directory. Replace it with the absolute path to this repo on your machine
**before** registering, e.g.:

PowerShell one-liner (run from the repo root):

```powershell
$here = (Get-Location).Path
Get-ChildItem scheduler\*.xml | ForEach-Object {
    (Get-Content $_.FullName -Raw) -replace '__PROJECT_PATH__', $here `
        | Set-Content $_.FullName -Encoding UTF8
}
```

Or edit each XML by hand and replace the `<WorkingDirectory>__PROJECT_PATH__</WorkingDirectory>`
line(s) with your absolute path.

## Register all three tasks (PowerShell or Command Prompt)

```bat
cd "<your-path>\investment-system-v2"
schtasks /Create /TN "InvestmentSystem-Hourly" /XML scheduler\hourly_rss.xml
schtasks /Create /TN "InvestmentSystem-Daily"  /XML scheduler\daily_briefing.xml
schtasks /Create /TN "InvestmentSystem-Weekly" /XML scheduler\weekly_research.xml
```

If a task already exists with that name, add `/F` to force-overwrite:
```bat
schtasks /Create /TN "InvestmentSystem-Daily" /XML scheduler\daily_briefing.xml /F
```

## Run on demand (test without waiting)

```bat
schtasks /Run /TN "InvestmentSystem-Daily"
schtasks /Run /TN "InvestmentSystem-Hourly"
```

## See task status

```bat
schtasks /Query /TN "InvestmentSystem-Daily" /V /FO LIST
```

## Delete tasks

```bat
schtasks /Delete /TN "InvestmentSystem-Hourly" /F
schtasks /Delete /TN "InvestmentSystem-Daily"  /F
schtasks /Delete /TN "InvestmentSystem-Weekly" /F
```

## If `python` isn't on PATH

Each XML uses bare `python` and assumes it resolves on PATH. If your scheduled
tasks fail with "The system cannot find the file specified", edit the
`<Command>python</Command>` line in each XML to your absolute Python path,
e.g.:

```xml
<Command>C:\Path\To\Python313\python.exe</Command>
```

You can find your Python path with:
```bat
where python
```

## Capturing logs

stdout/stderr from scheduled tasks does not appear anywhere by default.
If you want persistent logs, change each `<Exec>` block to wrap the call in
`cmd /c` with redirection. For example, in `hourly_rss.xml`:

```xml
<Exec>
  <Command>cmd</Command>
  <Arguments>/c python fetch.py --group hourly &gt;&gt; logs\schtasks-hourly.log 2&gt;&amp;1</Arguments>
  <WorkingDirectory>__PROJECT_PATH__</WorkingDirectory>
</Exec>
```

(Note: `>>` and `2>&1` must be XML-encoded as `&gt;&gt;` and `2&gt;&amp;1`.)

The `briefing.py` and `fetch.py` scripts already write their own structured
logs to `logs/briefing.log` and `logs/fetch.log` regardless of how they're
invoked, so for most needs the scheduled-task stdout is redundant.

## What the daily task produces

After the daily 07:00 run completes, you'll find:

- Fresh prices in `data/investment.db` (~50 yfinance tickers, FRED daily series, top-100 crypto)
- Today's briefing at `reports/briefings/YYYY-MM-DD.md` with Claude Haiku synthesis on top, raw data tables underneath
- Append to `logs/fetch.log` and `logs/briefing.log`
