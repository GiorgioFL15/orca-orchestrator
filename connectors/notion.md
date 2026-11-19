# Notion connector

Status: tested manually on 2026-11-17 (create, find by key, update status/executor/result); not tested: archive_card, adopting existing cards, PR link.

This connector is expected to run [the contract](CONTRACT.md) with the Notion MCP tools or the Notion API, whichever the operator has.

## Mapping

| Contract field | Notion property |
| --- | --- |
| `key` | text property holding the plan task id |
| `status` | the operator's status (or select) property |
| `executor` | select or text property |
| `pr_link` | URL property |
| `result` | text property |

## First run: ask the operator

1. Which database is the board? Save its id as `board.id`.
2. Which property is the status?
3. Which status values mean `todo`, `doing`, `done` and `blocked`?
4. Which properties hold the task id, executor, PR link and result?

Save the answers to `.orca-orchestrator/board.json` (shape in `board.example.json`).

## Operations

- `read_board`: query the named database; return key, title and status per page.
- `create_card`: create a page in the named database with the key and status `todo`.
- `update_card`: update only the mapped properties of the page found by key.
- `archive_card`: archive the page found by key.

## Known pitfall

A card created with a date range may keep only the start date. After `create_card`, read the page back and
`update_card` the end date if it is missing; the operator should not discover it later.

## Safety

- Upsert by key: query the named database with an equals filter on the key property (the Notion query tool or the API; not semantic search). Zero hits: create. One hit: update. More than one: stop and ask the operator.
- Never write to a page the operator did not name. `board.id` in `board.json` is the database (or data source) id; verify the page's parent equals it before every write. A name alone is not enough.
- Existing cards are adopted by stamping the plan task id on the key property (`update_card(key)`) after the operator maps them.
