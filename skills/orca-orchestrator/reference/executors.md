# Executors and the ladder

An **executor** is a provider plus a model: `claude:<model>` or `cursor:<model>`. Claude and Cursor are the
only providers in v1. Each Cursor model is a separate executor.

## The config file

`executors.json` (start from `templates/executors.json`, whose ids are examples, not a list of what you
have installed):

| Field | Meaning |
|---|---|
| `executors[].id` | `claude:<model>` or `cursor:<model>`. |
| `executors[].tier` | `cheap`, `standard` or `strong`: the operator's view of cost. |
| `executors[].max_complexity` | The hardest task complexity it may take: `low`, `medium` or `high`. |
| `executors[].capabilities` | Free-form tags, such as `edit`, `test`, `review`. |
| `executors[].blocked_until` | `null`, or an ISO date (`YYYY-MM-DD`) until which it is out (usage limit). |
| `ladder` | Executor ids in order of preference, cheapest first. |
| `allowed_models` | Optional allowlist of executor ids for this project. Empty means everything installed is allowed. |

Validate it from the checkout root:

```sh
python3 scripts/schema.py executors executors.json
```

## Building the ladder

1. `python3 scripts/executors.py discover` lists what is installed, from the CLIs at run time. Model names
   are never fixed in this repository because they change often. Cursor models come from
   `cursor-agent --list-models`. Claude has no list command, so when `claude --version` works the script
   offers the `opus`, `sonnet` and `haiku` aliases; add full model ids by hand if you want them.
2. Propose tiers and a ladder ordered cheap to strong. The tiers come from a name heuristic, not from the
   CLI. Add `--allowed ID,ID` after `propose` to keep only those executors. Write to a temporary file,
   validate, then move, so a failure never replaces a good config:
   ```sh
   python3 scripts/executors.py propose > executors.next.json \
     && python3 scripts/schema.py executors executors.next.json && mv executors.next.json executors.json
   ```
3. Cost and capability are not available from any CLI. Ask the operator to confirm or adjust each
   executor's tier, `max_complexity` and capabilities, and the ladder order. Then validate.

## How an executor is picked

`python3 scripts/pick.py executor --plan plan.json --task <id> --config executors.json` prints one
executor id, or `none`. The rules, from `pick_executor`:

- The executor must be on the ladder, in `allowed_models` when that list is not empty, not blocked, and
  have `max_complexity` at least the task's `complexity`.
- A `risk: high` task never goes to a `cheap` tier executor.
- The task's `executor_hint` wins when it passes those rules. Otherwise the first ladder entry that passes
  wins, which is the cheapest one that can do the job.
- `none`: nothing fits. Ask the operator to unblock, add or reorder an executor, or change the task.

## Starting a worker with it

Split the id at the first colon: `claude:sonnet` starts with
`orca orchestration worker-start --agent claude --model sonnet ...`, and `cursor:<model>` with
`--agent cursor --model <model>`. `--model` takes the provider's own model id.

Workers must be able to run without stopping at permission prompts that nobody answers. Configure the
agent's launch options in Orca before a real run. A worker parked on a prompt shows `observation.agentWait`
in `worker-show`; only a person can allow that prompt.

## A model the account does not accept

A provider can list a model its administrator blocks; it shows only when a worker starts, and the worker may
sit with its brief unsent. Before adding an unproven model to the ladder, run one trivial task on it (it costs
one paid call: ask the operator first) and add the model only if that worker answers. If a started worker sits
idle with the brief pasted but not sent, read its terminal with `worker-read`: a "model blocked" line means
block that executor in the config ([below](#usage-limits)) and retry on the next one.

## Usage limits

A usage limit is detected from a real worker failure (the provider's refusal text in `worker-read`) or
reported by the operator. A provider's usage percentage does not prove the provider will accept work.

When an executor hits its limit, record its return date:

```sh
python3 scripts/pick.py block --config executors.json --executor <id> --until YYYY-MM-DD > executors.next.json \
  && python3 scripts/schema.py executors executors.next.json && mv executors.next.json executors.json
```

`pick.py block` prints the new config; it does not edit the file. For an unknown executor id or a date
that is not `YYYY-MM-DD` it prints one `error:` line and exits 1, and the chain stops before `mv`, so
`executors.json` is left as it was. The executor stays out until the start of that day in UTC, and `pick.py executor` moves on to the next ladder entry that fits. Retry the failed
task with that executor ([recovery.md](recovery.md)).

Limit detection is not tested in this repository.

## Reviewer

The read-only reviewer of a high-risk task may be the same executor that did the work, or another one the
operator names. By default, pick it with `pick.py executor` for the same task.
