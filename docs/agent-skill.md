# Let your coding agent pick the model

Ask your agent "Which local model should I use for this?" and it helps you write a few tasks, runs JoulePick and explains the result. The skill works in Claude Code, Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode and other agents that read the open [Agent Skills](https://agentskills.io) format.

## Install it

**Claude Code:**

```sh
claude plugin marketplace add aditi-p31/joulepick
claude plugin install joulepick@aditi-p31-joulepick
```

**Most other agents.** You need Node.js:

```sh
npx skills add aditi-p31/joulepick --skill pick-efficient-local-model -g
```

**By hand.** Copy the folder [`skills/pick-efficient-local-model`](../skills/pick-efficient-local-model) to:

| Agent | Folder |
|---|---|
| Codex, Cursor, Gemini CLI, GitHub Copilot, OpenCode, Zed | `~/.agents/skills/` |
| Claude Code | `~/.claude/skills/` |

## Then ask

- "Which of my Ollama models is best for sorting support mails?"
- "I have 4 GB free. Which coding model should I download?"
- "Is the 7B model worth the extra energy on my prompts?"

## What it may do

It asks you before it installs a program, starts a long run or runs code that a model wrote. It has no code of its own: it is [one text file](../skills/pick-efficient-local-model/SKILL.md) that you can read first.

The Claude Code lines were run with version 2.1.223. The other lines come from the documentation of [`skills`](https://github.com/vercel-labs/skills) and of the agents, read on 2026-12-22.
