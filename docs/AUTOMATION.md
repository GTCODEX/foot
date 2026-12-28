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
- **Reachability is the open question.** GitHub runners sit in Azure US/EU
  regions. SportyBet's feed answers from this sandbox, but its behaviour from
  GitHub's IP ranges is unverified until the first run. `harvest.yml` therefore
  preflights the feed and fails with an explicit message rather than silently
  producing nothing.

## If the preflight fails

In order of effort:

1. **Run the harvester where the feed is reachable** — a machine in Nigeria, a
   small VPS, or a home connection — on a 10-minute scheduler, and let
   `nightly.yml` do the training on GitHub. The state branch is the interface
   between the two, so mixing hosts is fine.
2. **Proxy only the harvest job** through a Nigerian egress if the block is
   purely geographic.
3. **Cache what already exists** and let training proceed on the stored corpus
   while collection is sorted out — the corpus is the asset; the schedule is
   replaceable.

## Corpus today

304 events, 68 settled, 9,174 odds rows, 15 competitions. A settled result is what
trains the model, and the per-competition staking gate needs 8 settled
walk-forward calls per competition. At current volumes the first competitions
cross that bar within days, not weeks — which is the whole point of letting this
run unattended.
