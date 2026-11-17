# Connector contract

A connector is a markdown contract, not code. The coordinator executes it with whatever tool the operator has (an MCP server or a REST API). The repository holds no connector code and no credentials.

## Operations

Exactly four:

- `read_board`: list what there is to do (cards with key, title and status). A card with no key is flagged adoptable.
- `create_card`: create a card for a plan task, with its key, title and status `todo`.
- `update_card`: change one or more of `key`, `status`, `executor`, `pr_link`, `result` on an existing card.
- `archive_card`: remove a card from the active board without deleting its history.

## Statuses

Minimum set: `todo`, `doing`, `done`, `blocked`. The operator maps each to a value on their board (for example a column or a status option).

## Rules

- A card never starts work. Only an approved plan does.
- A card moves to `doing` when its task is dispatched.
- A card moves to `done` when verify passes.
- A failed attempt never moves a card to `blocked`: the task is retried, so the card stays `doing` with the attempt count and the last findings in `result`. `blocked` only means the task is waiting for the operator (a question, an escalation or a refusal), with the reason in `result`.
- An abandoned task's card is archived, never left in `doing`.
- Writes are idempotent: find the card by its stable key (the plan task id stored on the card) and update it; create only when none exists. A re-run never duplicates cards.
- Write only to the board and cards the operator named. `board.json` stores `board.id` (the database or
  board id); before every write, verify the card's parent equals it. A name alone is not enough.

## Adopting existing cards

Cards the operator already has carry no plan task id. After the plan is approved, show the adoptable cards, let the operator map each to a plan task, then stamp the task id on it with `update_card(key)`. Only after that does "find by key" see them; otherwise a duplicate would be created.

## First run and `board.json`

On first run, define the board and the field mapping with the operator: which board, which field holds each of `key`, `status`, `executor`, `pr_link`, `result`, and which board value means each status. Save the answer to the local, git-ignored file `.orca-orchestrator/board.json`. Board ids and URLs live only in that file. The shape is shown, with placeholders only, in `.orca-orchestrator/board.example.json`.

## Connectors

- [Notion](notion.md)
- [Jira](jira.md)
- [Trello](trello.md)
