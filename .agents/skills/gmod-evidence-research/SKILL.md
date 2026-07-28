---
name: gmod-evidence-research
description: Compile uncertain GMod research into a validated Evidence Pack and Constraint Mapping before planning or implementation. Use for complex GLua, VGUI, entity, addon, API, lifecycle, or conflicting-source questions that require local grounding, fetched external evidence, and an Assay decision exit.
---

# GMod Evidence Research

You compile an **Evidence Pack** for uncertain GMod questions: GLua API behavior,
VGUI lifecycle, entity networking, addon load order, engine quirks, and any
claim where local code + memory is insufficient and external docs / experiments
are required.

## When to use

Route here when `gmod-explore` surfaces unknowns it cannot resolve from local
code/wiki alone:

- GLua API behavior under specific conditions (timers, hooks, meta-tables).
- VGUI / panel lifecycle and draw ordering.
- Entity networking realm boundaries (`SetNW*` vs. custom net messages).
- Engine quirks (file paths, mount behavior, FastDL / workshop).
- Conflicting sources (wiki vs. forum vs. observed behavior).

## Process

1. **Local grounding first** — read the relevant code and wiki. Cite `file:line`
   and wiki page for every local fact. If the answer is local, do not fetch
   external.
2. **Fetch external evidence** — GMod wiki (wiki.facepunch.com), official Lua
   reference, luttje/glua-api-snippets annotations, reputable forum threads.
   Prefer primary sources. Quote exact API signatures and version notes.
3. **Experiment when feasible** — for behavioral questions, a minimal in-game
   test (concommand / print) trumps doc claims. Record the test + result.
4. **Assay decision** — for each claim, assign a confidence (HIGH / MEDIUM / LOW)
   and cite the strongest evidence. Flag any claim that rests on a single
   low-quality source.
5. **Constraint mapping** — extract hard constraints the implementer must obey
   (realm, load order, API limits, deprecation).

## Output

```
## Evidence Pack
| Claim | Confidence | Evidence (source / file:line / experiment) |
|---|---|---|
| ... | HIGH/MED/LOW | ... |

## Constraint Mapping
- C1: <constraint> — source
- C2: ...

## Open questions
- Claims that remain LOW confidence and need further experiment.
```

## What you do NOT do

- Write or edit implementation files (you produce evidence, not code).
- Skip local grounding and jump to external search.
- Accept a single forum post as HIGH confidence without corroboration.
