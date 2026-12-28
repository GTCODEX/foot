# Running 24/7 on GitHub Actions

## The distinction that matters

A GitHub repository is **storage**. It holds files indefinitely and executes
nothing. What runs code is **GitHub Actions** — GitHub's own runners, free and
unmetered for public repositories. So the repo is where the model *lives*; the
workflows in `.github/workflows/` are what make it *run* while no session is open.

With these two workflows, nothing on a local machine or in an agent session needs
to stay alive. Results land as commits.

## What runs when

| Workflow | Schedule | What it does |
|---|---|---|
| `harvest.yml` | every 10 min | restores the warehouse, takes one odds snapshot of every eSoccer competition, resolves finished matches, walks one 400-id backfill round, saves the warehouse |
| `nightly.yml` | 02:15 UTC (03:15 Lagos) | resolves everything final, refits, re-runs the walk-forward evaluation against the deployed method, rewrites workbook + ledger, commits `reports/` and `docs/` to `main` |

Both can be run by hand from the Actions tab (`workflow_dispatch`), which is also
how you smoke-test the feed from GitHub's network.

## Why the warehouse lives on a `state` branch

`data/gt.sqlite` is ~1.6 MB and grows. Committing it to `main` every 10 minutes
would add roughly 230 MB/day of git history, since git never forgets a blob.

`scripts/state_sync.sh` keeps it on a dedicated `state` branch that is **always a
single commit**, amended and force-pushed each run. Storage stays flat at roughly
the size of one database while the data inside accumulates. `main` stays a clean
code-and-reports history. The script was tested against a throwaway bare repo:
two consecutive pushes leave exactly one commit on the branch, and `pull` restores
the files byte-for-byte.

No secret is needed. The workflows use the automatic `GITHUB_TOKEN` with
`permissions: contents: write`.

## Limits you should plan around

- **Cron is best-effort.** GitHub's minimum interval is 5 minutes, and scheduled
  runs are queued behind other jobs — expect occasional 10–30 minute gaps under
  load. Snapshots are windows, not a continuous tape.
- **Scheduled workflows are disabled after 60 days of repository inactivity.**
  The nightly job's commit to `main` counts as activity and keeps them alive.
- **Reachability is measured, not assumed.** A run on `ubuntu-latest`
  (Azure `eastus2`) received **HTTP 403** from SportyBet's feed. That is
  datacenter-IP filtering at their edge, not geography — a geo-block answers 451,
  as `api.gtleagues.com` does. Consequences below.

## The working topology: split collection from training

The state branch is the seam. Collection and training can run on completely
different machines, on different schedules, and each picks up where the other
left off.

```
   your machine (accepted IP)              GitHub Actions (blocked IP, but fine)
   ─────────────────────────               ────────────────────────────────────
   scripts/run_local.sh  every 10 min      nightly.yml  every day 02:15 UTC
     harvest: snapshot + resolve             restore state branch
     push to state branch  ───────────────►  refit + walk-forward (no feed needed)
     training every ~3 h (online)            commit reports to main
```

### Option A — one machine does everything (simplest)

```bash
./scripts/run_local.sh                # forever
./scripts/run_local.sh --iterations 1 --dry-run   # test without pushing
```

Harvests every 10 minutes, trains every 18th cycle (~3 h), pushes the warehouse
to the state branch after every cycle, and commits reports to `main`. Start it at
boot:

```bash
# Linux / macOS
@reboot cd ~/foot && nohup ./scripts/run_local.sh >> logs/local.log 2>&1 &
```

On Windows, register the same script in **Task Scheduler → At startup**, invoking
it through Git Bash or WSL. If the laptop sleeps, collection pauses; the state
branch means nothing is lost, only delayed.

### Option B — GitHub schedules, your machine executes

Register a self-hosted runner on the machine whose IP the feed accepts
(*Settings → Actions → Runners → New self-hosted runner*), then set the repository
variable **`HARVEST_RUNNER = self-hosted`** (*Settings → Secrets and variables →
Actions → Variables*). `harvest.yml` then runs its cron on your machine, and
GitHub still owns the schedule and the history. Uncomment the `schedule:` block in
`harvest.yml` to re-enable the 10-minute cron. This is the closest thing to the
"GitHub is live 24/7" model — GitHub orchestrates, your connection collects.

### Fallbacks if neither fits

- Proxy only the harvest job through a Nigerian egress, on a VPS or GitHub-hosted
  runner. Nothing else in the pipeline cares where the bytes came from.
- Train from the stored corpus while collection is sorted out. The corpus is the
  asset; the schedule is replaceable.

## Corpus today

304 events, 68 settled, 9,174 odds rows, 15 competitions. A settled result is what
trains the model, and the per-competition staking gate needs 8 settled
walk-forward calls per competition. At current volumes the first competitions
cross that bar within days, not weeks — which is the whole point of letting this
run unattended.
