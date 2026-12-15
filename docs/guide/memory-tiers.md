# Memory Tiers

Total Recall uses a three-tier architecture inspired by human memory consolidation.

## The three tiers

### Working memory

- **Purpose**: Scratchpad for the current session. Immediate observations, in-progress notes.
- **Capacity**: 2,000 memories (overridable with `TOTAL_RECALL_WORKING_CAP`)
- **Lifetime**: Short — decays quickly if not accessed
- **Use it for**: Bugs found right now, decisions still being debated, scratch notes

```bash
total-recall store 'Spotted a null pointer in auth.go line 142' --tier working
```

### Episodic memory

- **Purpose**: Recent events and observations that should persist across sessions.
- **Capacity**: 10,000 memories
- **Lifetime**: Medium — promoted to semantic when accessed ≥ 3 times
- **Use it for**: Feature decisions, meeting notes, investigation findings

```bash
total-recall store 'Decided: use connection pool size 20' --tier episodic
```

### Semantic memory

- **Purpose**: Permanent long-term knowledge.
- **Capacity**: 100,000 memories
- **Lifetime**: Permanent — never evicted by decay
- **Use it for**: Architecture decisions, stable facts, documentation summaries

```bash
total-recall store 'The auth service uses RS256 JWT. Public key at /etc/keys/auth.pub' --tier semantic
```

## Automatic promotion

Memories self-promote without your intervention:

1. `sleep` command runs heuristic promotion: episodic memories accessed ≥ 3 times → semantic
2. `consolidate` deduplicates near-identical memories (cosine ≥ 0.92)
3. `decay` evicts cold working/episodic memories by Ebbinghaus score

The dream daemon runs all of these automatically while your machine is idle.

## Decay scoring

Decay score = `tanh(access_count / 5) × exp(-idle_days / half_life)`

- `access_count` — how many times the memory was retrieved by search
- `idle_days` — days since last access
- `half_life` — default 30 days, configurable with `--half-life`

Memories below threshold 0.05 are candidates for eviction. Semantic memories are never evicted.

Always run `decay --dry-run` first to preview what would be removed:

```bash
total-recall decay --dry-run
total-recall decay --half-life 14 --threshold 0.1
```
