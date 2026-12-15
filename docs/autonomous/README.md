# Autonomous Agent

Total Recall includes an autonomous agent stack built on top of your memory database. While your machine is idle, the dream engine consolidates memories, analyses your task backlog, and can autonomously draft code changes on git branches.

## How it works

```
total-recall boot . --dream --backlog
         │
         ├─ live-sync           ← indexes file changes continuously
         ├─ Memory Explorer     ← force-graph visualization in browser
         └─ DreamScheduler      ← idle daemon
                  │
                  ├─ After --idle minutes of inactivity:
                  │    1. sleep cycle     (episodic → semantic promotion)
                  │    2. consolidate     (dedup near-duplicates)
                  │    3. enrichment      (tag + link memories)
                  │    └─ backlog agent   (Claude drafts code for tasks)
                  │
                  └─ Morning:
                       total-recall morning-report
                       total-recall approve dream/20260601-0300
```

## Full autonomous stack — one command

```bash
export ANTHROPIC_API_KEY=sk-ant-…
# or
export GITHUB_TOKEN=ghp_…

total-recall boot . --dream --backlog
```

At startup this:
1. Indexes your source tree
2. Opens the Memory Explorer
3. Starts the idle dream daemon

When the machine is idle for 20 minutes, a dream cycle runs automatically.

## Check what happened

```bash
total-recall morning-report
```
