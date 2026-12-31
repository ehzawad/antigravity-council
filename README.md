# Antigravity Council

A Claude Code plugin that lets Claude work with other AI models on your task. Workers run through the Antigravity CLI (`agy`), on any model your account offers. They are told to test your request and Claude's conclusions, not just agree. Claude checks their evidence and gives you one answer.

![You ask Claude. Claude briefs workers in a separate copy of your project, checks the evidence and edits they return, and gives you one answer.](assets/how-it-works.svg)

## Install

You need Claude Code 2.1 or later, `agy` 1.6.6 or later ([installed and signed in](https://antigravity.google/docs/install?tab=cli)), and Python 3.11 or later, on macOS or Linux.

```zsh
claude plugin marketplace add ehzawad/antigravity-council
claude plugin install antigravity-council@antigravity-council
```

Then start a new Claude Code session. When its worker profiles are missing, Claude adds them to `~/.gemini/config/agents`.

To update:

```zsh
claude plugin marketplace update antigravity-council
claude plugin update antigravity-council@antigravity-council
```

## Use

```text
/antigravity-council:antigravity-council use <model-id> to find out why this test fails, and fix it
```

Or just ask, for example:

- "Ask the council if this migration is safe. Read-only."
- "Have two models each fix this, and keep the better one."

`agy models` lists the model IDs. If you name none, workers use `agy`'s default. A model you name is never swapped for another.

## What workers can do

Full access is the default in every project. Say "reconcile with Antigravity Council" and the workers get it, with nothing to set up or approve. For less, add "read-only" to your request.

| Access | Edit files | Run commands | Network |
|---|---|---|---|
| **full** (default) | yes | yes | yes |
| **read** | no | sandboxed | no |
| **write** | yes | no | no |
| **execute** | yes | sandboxed | no |

Full access is what workers can do, not what they must do: they are told to edit only when the task calls for it. For `write` or `execute`, ask for a restricted writer or executor.

> [!WARNING]
> Full access means your account's privileges with no approval prompts. It is not a sandbox: use an isolated machine for code you don't trust. Workers are told not to commit, push or deploy unless you asked for it. Whatever they read goes to the model provider.

The restricted modes rely on `agy`'s own sandbox and rules, tested on macOS only.

## Where changes go

![By default workers share one copy of your files, and Claude reviews and lands the result. For competing changes each worker gets its own copy, and Claude lands one.](assets/workspaces.svg)

- The copy is a git worktree that includes your uncommitted work. Ignored files, such as `.env`, are left out.
- Landing is all or nothing, and is refused if you changed the same files in the meantime. Nothing is committed for you.
- Read-only councils read your project directly. Ask for "live" if you want workers to edit it directly.
- The worktree and its branch are kept. The branch contains your uncommitted files, so delete it before `git push --all`.

## Good to know

- Full workers check their own draft before replying. This catches mistakes but can take about half of the run time, so ask to skip it for quick questions.
- Workers use your `agy` quota. By default, up to six run at once, with 60 minutes per turn.
- Runs are kept in `~/.local/state/antigravity-council` until you delete them.

More detail: [how runs work](plugins/antigravity-council/skills/antigravity-council/references/runtime-contract.md), [choosing models](plugins/antigravity-council/skills/antigravity-council/references/model-selection.md), [changelog](CHANGELOG.md).

## License

[MIT](LICENSE). See also the [notice](NOTICE).
